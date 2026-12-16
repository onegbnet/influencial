"""知乎网页登录的保活（任务 zhihu_login）。

知乎视频的封面要带所有者网页登录的 cookie（z_c0），这份 cookie 由所有者在后台「凭据」里填（creds.py）。
所有者 2026-11-04 说知乎在 cookie 过期前刷新网页就能拿到新的，所以这个任务每天带着存下的整套 cookie 打开一次知乎首页，
Set-Cookie 里发回来的都存下换上（z_c0 换了就记下它的新到期时间），再问一次 `api/v4/me` 确认还登录着。
知乎刷新时会不会换发 z_c0 要实测：状态里写明这一次换没换（2026-11-04 第一轮没换，只发了 BEC、_xsrf 这些小 cookie）。
知乎没发 z_c0 时不知道它的到期时间，就按 z_c0 里带的签发时间加 180 天推算（z_c0 是 `2|1:0|10:<签发时间>|4:z_c0|…` 的格式；
2026-11-04 拿一份核过，浏览器里记的到期正好是签发后 180 天）。离到期不到 14 天还没换发，就报 need_login 让所有者重新填，不等它真失效。
没登录（401、need_login）记 auth_invalid，被风控拦（403）这一轮停下记 error。日志和状态里只写 cookie 的名字，不写值。
"""

import json
import time
import urllib.error
import urllib.request

import creds
from common import cfg, log, now
from store import set_status

JOB = "zhihu_login"
SESSION = "zhihu"
HOME = "https://www.zhihu.com/"
ME = "https://www.zhihu.com/api/v4/me"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
LIMIT = 4 << 20
RETRY = 3600
# z_c0 的有效期（签发后 180 天）和提前多久提醒重新填。
LIFETIME = 180 * 86400
WARN_BEFORE = 14 * 86400


class FetchError(Exception):
    pass


def every() -> int:
    return cfg(JOB, "every_seconds")


def _open(url: str, cookies: dict, accept: str) -> tuple[int, bytes, dict]:
    """发请求，返回 (状态码, 响应体, Set-Cookie 里的 名字 → (值, 到期时间))。HTTP 出错也照样返回，由调用方判断。"""
    headers = {"User-Agent": UA, "Accept": accept, "Referer": HOME,
               "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
            status, raw, hdrs = resp.status, resp.read(LIMIT + 1), resp.headers
    except urllib.error.HTTPError as e:
        status, raw, hdrs = e.code, e.read(LIMIT + 1), e.headers
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"连不上（{e}）")
    return status, raw, creds.set_cookies(hdrs)


def issued_at(z_c0: str) -> int | None:
    parts = z_c0.split("|")
    if len(parts) < 3 or parts[0] != "2":
        return None
    try:
        return int(parts[2].partition(":")[2])
    except ValueError:
        return None


def _day(ts: int | None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts + 8 * 3600)) if ts else "不详"


_last_state = None


def _report(conn, state: str, message: str) -> None:
    global _last_state
    set_status(conn, JOB, state, message)
    if (state, message) != _last_state:
        log(f"{JOB}: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    cookies = creds.cookies(SESSION)
    if not cookies.get("z_c0"):
        _report(conn, "no_secret", "还没有知乎网页的登录 cookie（z_c0）：要所有者在后台「凭据」里填")
        return None
    s = creds.session(SESSION) or {}
    merged = dict(cookies)
    changed: list[str] = []
    new_expiry = None

    def take(set_cookies: dict) -> None:
        nonlocal new_expiry
        for name, (value, exp) in set_cookies.items():
            # 空值或已经过期的是知乎要删这个 cookie：不跟着删，登录还在不在由下面问 api/v4/me 判断。
            if not value or (exp is not None and exp <= now()) or len(value) > creds.MAX_VALUE:
                continue
            if merged.get(name) != value and name not in changed:
                changed.append(name)
            merged[name] = value
            if name == "z_c0" and exp:
                new_expiry = exp

    try:
        status, _, got = _open(HOME, merged, "text/html")
        if status >= 500:
            raise FetchError(f"知乎首页回 HTTP {status}")
        take(got)
        status, body, got = _open(ME, merged, "application/json")
        take(got)
    except FetchError as e:
        _report(conn, "error", f"没续上：{e}")
        return RETRY
    try:
        d = json.loads(body)
    except ValueError:
        d = {}
    err = d.get("error") if isinstance(d, dict) and isinstance(d.get("error"), dict) else {}
    if status == 401 or err.get("need_login"):
        _report(conn, "auth_invalid", f"知乎网页的登录失效了（HTTP {status} code {err.get('code')}）：要所有者重新登录知乎、在后台「凭据」里填新的 z_c0")
        return None
    if status == 403:
        _report(conn, "error", f"被知乎拦了（HTTP 403 code {err.get('code')}），这一轮停下")
        return RETRY
    if status != 200 or not d.get("id"):
        _report(conn, "error", f"api/v4/me 回 HTTP {status}，认不出是不是登录着")
        return RETRY
    renewed = "z_c0" in changed
    # 到期时间：这次换发且带了到期的用它；否则（换发了没带、或者以前记的就是推算的）按签发时间推算；以前记过明确的就沿用。
    if renewed and new_expiry:
        z_expires, estimated = new_expiry, False
    elif renewed or not s.get("expires_at") or s.get("expires_estimated", True):
        issued = issued_at(merged["z_c0"])
        z_expires, estimated = (issued + LIFETIME, True) if issued else (s.get("expires_at"), bool(s.get("expires_estimated")))
    else:
        z_expires, estimated = s["expires_at"], False
    if changed or z_expires != s.get("expires_at"):
        creds.put_session(SESSION, {**s, "cookies": merged, "via": "refresh" if renewed else (s.get("via") or "paste"),
                                    "expires_at": z_expires, "expires_estimated": estimated,
                                    **({"refreshed_at": now()} if renewed else {})})
    until = f"到期{'约' if estimated else ''} {_day(z_expires)}" + ("，按签发时间推算" if estimated else "")
    others = [n for n in changed if n != "z_c0"]
    tail = f"；另外换上了 {'、'.join(sorted(others))}" if others else ""
    if renewed:
        _report(conn, "ok", f"登录有效，知乎这次换发了新的 z_c0，{until}{tail}")
    elif z_expires and z_expires - now() < WARN_BEFORE:
        _report(conn, "need_login", f"登录还有效，但 z_c0 快到期了（{until}），知乎一直没换发：要所有者重新登录知乎、在后台「凭据」里填新的{tail}")
    else:
        _report(conn, "ok", f"登录有效，知乎这次没换发 z_c0（{until}）{tail}")
    return None
