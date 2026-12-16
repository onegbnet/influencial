"""B站登录：扫码登录，和登录状态的保活（任务 bilibili_login）。

所有者 2026-11-04 定的：B站的登录不再从浏览器复制 SESSDATA，而是在后台扫码登录，之后由程序自己续期。
扫码登录拿到的是程序自己的一次登录，跟所有者浏览器里那次互不相干，他在浏览器里退出也不影响这边。
接口照 B站网页端（bilibili-API-collect 整理的登录和 cookie 刷新文档，bilibili-api 库 17.x 照着实现的那一套）：

- **扫码**：`x/passport-login/web/qrcode/generate` 给一个地址（做成二维码）和 qrcode_key；轮询 `…/qrcode/poll`，
  86101 还没扫、86090 扫了还没确认、86038 过期，0 是成了：data.url 的查询串和 Set-Cookie 里是整套 cookie，
  data.refresh_token 是续期令牌（网页端存在 localStorage 的 ac_time_value，只有登录那一刻给）。
- **续期**：`…/web/cookie/info?csrf=<bili_jct>` 问要不要续；要续就用 B站写死的公钥（RSA-OAEP，SHA-256）加密
  `refresh_<毫秒时间戳>` 当路径取 `www.bilibili.com/correspond/1/<路径>`，页面里 `<div id="1-name">` 是 refresh_csrf；
  再 POST `…/web/cookie/refresh`（csrf、refresh_csrf、source=main_web、refresh_token）换来新 cookie 和新的续期令牌，
  最后 POST `…/web/confirm/refresh`（新的 csrf、旧的 refresh_token）让旧的作废。
新 cookie 一拿到就先存下，再去确认，确认失败也不丢。
"""

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

import creds
from common import cfg, log, now
from store import set_status

JOB = "bilibili_login"
SESSION = "bilibili"
PASSPORT = "https://passport.bilibili.com/x/passport-login/web"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
LIMIT = 1 << 20
RETRY = 3600
NOT_LOGGED_IN = -101
# 扫码的几种状态码
QR_WAITING, QR_SCANNED, QR_EXPIRED = 86101, 86090, 86038
# B站的二维码三分钟过期；进程里记着的扫码会话多留一会儿再清。
QR_TTL = 200
COOKIE_NAMES = ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid")

# B站网页端写死的公钥，续期时加密 correspond 路径用。
PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg
Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71
nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40
JNrRuoEUXpabUzGB8QIDAQAB
-----END PUBLIC KEY-----"""


class FetchError(Exception):
    pass


class LoggedOut(Exception):
    pass


def every() -> int:
    return cfg(JOB, "every_seconds")


# ---- RSA-OAEP（SHA-256，MGF1-SHA-256，空标签）：只为加密一句话，不值得为它加一个依赖 ----

def _der(buf: bytes, i: int) -> tuple[int, int, int]:
    """读一个 DER 元素的头：返回 (标签, 内容起点, 内容终点)。"""
    tag, n = buf[i], buf[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(buf[i:i + k], "big")
        i += k
    return tag, i, i + n


def public_numbers(pem: str) -> tuple[int, int]:
    """SubjectPublicKeyInfo 里的 (n, e)：SEQUENCE { 算法, BIT STRING { 0, SEQUENCE { n, e } } }。"""
    der = base64.b64decode("".join(l for l in pem.strip().splitlines() if not l.startswith("-----")))
    _, i, _ = _der(der, 0)              # 外层 SEQUENCE
    _, _, i = _der(der, i)              # 跳过算法
    tag, i, _ = _der(der, i)            # BIT STRING
    if tag != 0x03 or der[i] != 0:
        raise ValueError("不是 RSA 公钥")
    _, i, _ = _der(der, i + 1)          # RSAPublicKey SEQUENCE
    _, a, b = _der(der, i)
    n = int.from_bytes(der[a:b], "big")
    _, a, b2 = _der(der, b)
    return n, int.from_bytes(der[a:b2], "big")


def _mgf1(seed: bytes, length: int) -> bytes:
    out = b""
    c = 0
    while len(out) < length:
        out += hashlib.sha256(seed + c.to_bytes(4, "big")).digest()
        c += 1
    return out[:length]


def oaep_encrypt(msg: bytes, n: int, e: int, seed: bytes | None = None) -> bytes:
    k = (n.bit_length() + 7) // 8
    h = 32
    if len(msg) > k - 2 * h - 2:
        raise ValueError("要加密的内容太长")
    db = hashlib.sha256(b"").digest() + b"\x00" * (k - len(msg) - 2 * h - 2) + b"\x01" + msg
    seed = seed if seed is not None else os.urandom(h)
    masked_db = bytes(a ^ b for a, b in zip(db, _mgf1(seed, k - h - 1)))
    masked_seed = bytes(a ^ b for a, b in zip(seed, _mgf1(masked_db, h)))
    m = int.from_bytes(b"\x00" + masked_seed + masked_db, "big")
    return pow(m, e, n).to_bytes(k, "big")


def correspond_path(ts_ms: int | None = None) -> str:
    n, e = public_numbers(PUBLIC_KEY)
    ts_ms = ts_ms if ts_ms is not None else int(time.time() * 1000)
    return oaep_encrypt(f"refresh_{ts_ms}".encode(), n, e).hex()


# ---- 请求 ----

def _decoded(body: bytes, encoding: str | None, path: str) -> bytes:
    """按 Content-Encoding 解压。www.bilibili.com 的网页（correspond 页面也是）不管请求里要没要，都回 gzip，
    urllib 不会自己解；不解的话页面里的 refresh_csrf 永远找不到。passport 的接口回的是没压缩的 JSON。"""
    enc = (encoding or "").strip().lower()
    if enc in ("", "identity"):
        return body
    if enc not in ("gzip", "x-gzip", "deflate"):
        raise FetchError(f"不认识的压缩方式 {enc}：{path}")
    try:
        # 32 + MAX_WBITS：gzip 和 zlib 的头都认；解出来最多 LIMIT + 1 字节，超了下面照样按太大报错。
        out = zlib.decompressobj(32 + zlib.MAX_WBITS).decompress(body, LIMIT + 1)
    except zlib.error as e:
        raise FetchError(f"解压不了（{e}）：{path}")
    if len(out) > LIMIT:
        raise FetchError(f"解压后超过 {LIMIT} 字节：{path}")
    return out


def _request(url: str, cookies: dict | None = None, form: dict | None = None) -> tuple[bytes, dict]:
    """GET（form 为 None）或 POST 表单。返回 (正文, Set-Cookie 里的 名字 → 值)。"""
    headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com/", "Origin": "https://www.bilibili.com"}
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    path = urllib.parse.urlparse(url).path
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=30) as resp:
            got = {}
            for h in resp.headers.get_all("Set-Cookie") or []:
                name, _, rest = h.partition("=")
                got[name.strip()] = rest.split(";", 1)[0]
            body = resp.read(LIMIT + 1)
            encoding = resp.headers.get("Content-Encoding")
    except urllib.error.HTTPError as e:
        raise FetchError(f"HTTP {e.code}：{path}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"连不上：{path}（{e}）")
    if len(body) > LIMIT:
        raise FetchError(f"超过 {LIMIT} 字节：{path}")
    return _decoded(body, encoding, path), got


def _json(body: bytes, what: str) -> dict:
    try:
        return json.loads(body)
    except ValueError as e:
        raise FetchError(f"{what} 回的不是 JSON（{e}）")


def _session_from(cookies: dict, refresh_token: str, via: str) -> dict:
    s = {"cookies": {k: cookies[k] for k in COOKIE_NAMES if cookies.get(k)}, "refresh_token": refresh_token, "via": via,
         "expires_at": creds.sessdata_expires(cookies.get("SESSDATA", "")), "account": cookies.get("DedeUserID")}
    if via == "refresh":
        s["refreshed_at"] = now()
    return s


# ---- 扫码登录：后台经接口进程、抓取进程的内网接口（inbox.py）调这两个 ----

_qr: dict[str, dict] = {}
_qr_lock = threading.Lock()


def qr_start() -> dict:
    """要一个登录二维码。返回 {id, url}：url 由后台页面画成二维码，id 用来轮询。"""
    body, _ = _request(f"{PASSPORT}/qrcode/generate?source=main-fe-header")
    d = _json(body, "qrcode/generate")
    data = d.get("data") or {}
    if d.get("code") != 0 or not data.get("url") or not data.get("qrcode_key"):
        raise FetchError(f"qrcode/generate 报错 code {d.get('code')}：{d.get('message')}")
    qid = secrets.token_urlsafe(12)
    with _qr_lock:
        for k in [k for k, v in _qr.items() if v["at"] < now() - QR_TTL]:
            del _qr[k]
        _qr[qid] = {"key": data["qrcode_key"], "at": now()}
    return {"id": qid, "url": data["url"], "expires_in": 180}


def qr_poll(qid: str, conn=None) -> dict:
    """问一次扫码的进展：waiting / scanned / expired / done（done 时登录状态已经存好）。"""
    with _qr_lock:
        q = _qr.get(qid)
    if not q or q["at"] < now() - QR_TTL:
        return {"state": "expired"}
    body, set_cookies = _request(f"{PASSPORT}/qrcode/poll?" + urllib.parse.urlencode(
        {"qrcode_key": q["key"], "source": "main-fe-header"}))
    d = _json(body, "qrcode/poll")
    data = d.get("data") or {}
    code = data.get("code")
    if d.get("code") != 0:
        raise FetchError(f"qrcode/poll 报错 code {d.get('code')}：{d.get('message')}")
    if code == QR_WAITING:
        return {"state": "waiting"}
    if code == QR_SCANNED:
        return {"state": "scanned"}
    if code == QR_EXPIRED:
        return {"state": "expired"}
    if code != 0:
        raise FetchError(f"qrcode/poll data.code {code}：{data.get('message')}")
    # 成了：cookie 在 Set-Cookie 里，也在 data.url 的查询串里（两处都看，Set-Cookie 优先），值都保持原样不解码。
    got = {}
    for pair in urllib.parse.urlparse(data.get("url") or "").query.split("&"):
        k, _, v = pair.partition("=")
        if k in COOKIE_NAMES and v:
            got[k] = v
    got.update({k: v for k, v in set_cookies.items() if k in COOKIE_NAMES and v})
    if not got.get("SESSDATA") or not got.get("bili_jct") or not data.get("refresh_token"):
        raise FetchError("扫码成了，但没拿到 SESSDATA、bili_jct 或续期令牌")
    s = _session_from(got, data["refresh_token"], "qr")
    creds.put_session(SESSION, s)
    with _qr_lock:
        _qr.pop(qid, None)
    log(f"{JOB}: 扫码登录成功（UID {s['account']}）")
    if conn is not None:
        _report(conn, "ok", _ok_message(s, "扫码登录成功"))
    return {"state": "done", "account": s["account"], "expires_at": s["expires_at"]}


# ---- 保活 ----

_last_state = None


def _report(conn, state: str, message: str) -> None:
    global _last_state
    set_status(conn, JOB, state, message)
    if (state, message) != _last_state:
        log(f"{JOB}: [{state}] {message}")
        _last_state = (state, message)


def _day(ts: int | None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts + 8 * 3600)) if ts else "不详"


def _ok_message(s: dict, head: str) -> str:
    return f"{head}（UID {s.get('account')}），登录到期 {_day(s.get('expires_at'))}（北京时间）"


def refresh(s: dict) -> dict:
    """续一次期，返回新的登录状态（已经存好）。"""
    old_cookies, old_token = s["cookies"], s["refresh_token"]
    body, _ = _request(f"https://www.bilibili.com/correspond/1/{correspond_path()}", old_cookies)
    m = re.search(rb'<div id="1-name">(.+?)</div>', body)
    if not m:
        raise FetchError("correspond 页面里没有 refresh_csrf")
    body, set_cookies = _request(f"{PASSPORT}/cookie/refresh", old_cookies, {
        "csrf": old_cookies.get("bili_jct", ""), "refresh_csrf": m.group(1).decode(), "source": "main_web",
        "refresh_token": old_token})
    d = _json(body, "cookie/refresh")
    if d.get("code") == NOT_LOGGED_IN:
        raise LoggedOut(f"cookie/refresh code {d.get('code')}：{d.get('message')}")
    new_token = (d.get("data") or {}).get("refresh_token")
    if d.get("code") != 0 or not new_token or not set_cookies.get("SESSDATA") or not set_cookies.get("bili_jct"):
        raise FetchError(f"cookie/refresh 报错 code {d.get('code')}：{d.get('message')}")
    new = _session_from({**old_cookies, **set_cookies}, new_token, "refresh")
    creds.put_session(SESSION, new)
    body, _ = _request(f"{PASSPORT}/confirm/refresh", new["cookies"], {"csrf": new["cookies"]["bili_jct"], "refresh_token": old_token})
    d = _json(body, "confirm/refresh")
    if d.get("code") != 0:
        log(f"{JOB}: 新 cookie 已存好，但确认作废旧的那步报错 code {d.get('code')}：{d.get('message')}")
    return new


def run(conn) -> int | None:
    s = creds.session(SESSION)
    if not s or not s.get("refresh_token"):
        _report(conn, "need_login", "还没在后台扫码登录 B站：现在没有续期令牌，登录到期了就得重新登录（后台「凭据」里点「扫码登录」）")
        return None
    try:
        body, _ = _request(f"{PASSPORT}/cookie/info?" + urllib.parse.urlencode({"csrf": s["cookies"].get("bili_jct", "")}), s["cookies"])
        d = _json(body, "cookie/info")
        if d.get("code") == NOT_LOGGED_IN:
            raise LoggedOut(f"cookie/info code {d.get('code')}：{d.get('message')}")
        if d.get("code") != 0:
            raise FetchError(f"cookie/info 报错 code {d.get('code')}：{d.get('message')}")
        if not (d.get("data") or {}).get("refresh"):
            _report(conn, "ok", _ok_message(s, "登录有效，B站说还不用续期"))
            return None
        s = refresh(s)
        _report(conn, "ok", _ok_message(s, "续期了"))
        return None
    except LoggedOut as e:
        _report(conn, "auth_invalid", f"B站的登录失效了（{e}）：要在后台「凭据」里重新扫码登录")
        return None
    except FetchError as e:
        _report(conn, "error", f"续期没成：{e}")
        return RETRY
