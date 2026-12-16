"""抓取用到的凭据，由抓取进程自己存、自己续（所有者 2026-11-04 定的：在后台直接填、扫码登录，不经运维）。

存在数据卷的 creds/creds.json（目录 700、文件 600，只有抓取容器读得到），接口进程和数据库里都不留。分两类：
- **值**（KEYS）：API key、Access Secret，所有者在后台粘贴，不会自己过期。
- **登录状态**（SESSIONS）：一整套 cookie（B站扫码登录拿到的还带续期令牌），由各平台的保活任务续期、写回。
读的时候先看这里，没有再退回 运维 放的凭证文件（secrets/influencial.env）：这几样以前是 运维 放的，后台还没填时照常能用。
对外（后台）只给「有没有、哪来的、什么时候设的、什么时候到期」，值本身只有抓取任务自己读。
"""

import email.utils
import json
import os
import threading
import urllib.parse

from common import DATA, load_secrets, now

STORE = DATA / "creds" / "creds.json"
MAX_VALUE = 4096

# 后台里每样凭据的编号（跟前端 fe/src/lib/credentials.ts 的 id 一样）→ 凭证文件里的名字、填了新的要马上重跑的任务。
KEYS = {
    "zhihu-secret": ("ZHIHU_ACCESS_SECRET", ("zhihu",)),
    "flickr-key": ("FLICKR_API_KEY", ("flickr", "flickr_details")),
    "youtube-key": ("YOUTUBE_API_KEY", ("youtube",)),
    # Instagram 的长期令牌：所有者在 Meta 开发者后台生成、粘贴一次，之后由 instagram_login 每天刷新、换上新的（put_value）。
    "instagram-token": ("INSTAGRAM_ACCESS_TOKEN", ("instagram", "instagram_login")),
    # 微信公众号（认证号）的 AppID 和 AppSecret：不会自己过期，重置 Secret 才会换；调用方的出口 IP 要在公众号后台的 IP 白名单里。
    "wechat-appid": ("WECHAT_APPID", ("wechat",)),
    "wechat-secret": ("WECHAT_APPSECRET", ("wechat",)),
    # 对话框用的 Telegram 机器人令牌（telegram.py）：所有者在 @BotFather 建机器人时拿到，不会自己过期，在 @BotFather 里 /revoke 才换。
    # 它不是定时任务，是一直开着的收消息线程，每一轮现读令牌，换了下一轮就用新的。
    "telegram-token": ("TELEGRAM_BOT_TOKEN", ("telegram",)),
    # 回 hi@ 邮件用的 Mailgun 钥匙（mail.py）：别的程序共用同一把的话，那边换了这里也要换。
    # 回信的时候现读，不是定时任务。
    "mailgun-key": ("MAILGUN_API_KEY", ()),
}
# 登录状态的编号 → 后台编号、凭证文件里那个 cookie 的名字和它在 cookie 里叫什么、换了登录要马上重跑的任务。
SESSIONS = {
    "zhihu": ("zhihu-cookie", "ZHIHU_Z_C0", "z_c0", ("zhihu_video", "zhihu_login")),
    "bilibili": ("bilibili-cookie", "BILIBILI_SESSDATA", "SESSDATA", ("bilibili", "bilibili_login")),
    "douban": ("douban-cookie", "DOUBAN_DBCL2", "dbcl2", ("douban", "douban_login")),
}
# 后台能直接粘贴的：三个值，加知乎的 z_c0、豆瓣的 dbcl2（这两家没做扫码登录）。B站只走扫码，扫码才拿得到续期令牌。
PASTE_SESSIONS = {"zhihu-cookie": "zhihu", "douban-cookie": "douban"}
# 豆瓣发的 dbcl2 带双引号（"用户号:串"）：粘贴时去掉的引号再加回去，跟豆瓣发回来的一样，保活任务比新旧时才不会当成换发了。
QUOTED = {"dbcl2"}

_lock = threading.Lock()


class BadValue(Exception):
    pass


def _load() -> dict:
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _save(d: dict) -> None:
    STORE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(STORE.parent, 0o700)
    tmp = STORE.with_name(STORE.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STORE)


def _clean(value) -> str:
    """后台粘贴来的值：去掉两头的空白和引号；空的、太长的、带换行或控制字符的不收。"""
    if not isinstance(value, str):
        raise BadValue("值要是字符串")
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1].strip()
    if not v:
        raise BadValue("值是空的")
    if len(v) > MAX_VALUE:
        raise BadValue(f"值太长（超过 {MAX_VALUE} 个字符），多半粘错了")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in v):
        raise BadValue("值里有换行或控制字符，多半粘错了")
    return v


def get(env_name: str) -> str:
    """一个值：后台填的优先，没有就用 凭证文件里的。"""
    for key_id, (name, _) in KEYS.items():
        if name == env_name:
            v = _load().get("values", {}).get(key_id, {}).get("value")
            if v:
                return v
    return load_secrets().get(env_name, "")


def cookies(session: str) -> dict:
    """一个平台的整套登录 cookie：后台填的或扫码登录的优先，没有就用 凭证文件里那一个 cookie，都没有是空表。"""
    s = _load().get("sessions", {}).get(session)
    if s and s.get("cookies"):
        return dict(s["cookies"])
    _, env_name, cookie_name, _ = SESSIONS[session]
    v = load_secrets().get(env_name, "")
    return {cookie_name: v} if v else {}


def session(name: str) -> dict | None:
    s = _load().get("sessions", {}).get(name)
    return dict(s) if s else None


def set_value(key_id: str, value) -> tuple[str, ...]:
    """后台粘贴了一个值。返回要马上重跑的任务。"""
    if key_id in PASTE_SESSIONS:
        name = PASTE_SESSIONS[key_id]
        cookie_name = SESSIONS[name][2]
        v = _clean(value)
        put_session(name, {"cookies": {cookie_name: f'"{v}"' if cookie_name in QUOTED else v}, "via": "paste"})
        return SESSIONS[name][3]
    if key_id not in KEYS:
        raise BadValue(f"没有这样凭据：{key_id}")
    v = _clean(value)
    with _lock:
        d = _load()
        d.setdefault("values", {})[key_id] = {"value": v, "set_at": now()}
        _save(d)
    return KEYS[key_id][1]


def value_info(key_id: str) -> dict | None:
    """一个值的存档（值本身、设置时间、刷新和到期时间）；没有是 None。只给保活任务用。"""
    v = _load().get("values", {}).get(key_id)
    return dict(v) if v and v.get("value") else None


def put_value(key_id: str, value: str, **meta) -> None:
    """保活任务换上刷新后的值，meta 记刷新和到期时间。set_at 沿用粘贴那次的。"""
    with _lock:
        d = _load()
        old = d.setdefault("values", {}).get(key_id) or {}
        d["values"][key_id] = {"value": value, "set_at": old.get("set_at") or now(), **meta}
        _save(d)


def put_session(name: str, s: dict) -> None:
    """存一个平台的登录状态（扫码登录、续期、粘贴都走这里）。set_at 是这次登录开始的时间，续期时沿用。"""
    with _lock:
        d = _load()
        old = d.get("sessions", {}).get(name) or {}
        s = dict(s)
        s.setdefault("set_at", old.get("set_at") if s.get("via") == "refresh" else now())
        s["saved_at"] = now()
        d.setdefault("sessions", {})[name] = s
        _save(d)


def cookie_expiry(attrs: list[str]) -> int | None:
    """Set-Cookie 里一个 cookie 的到期时间（attrs 是分号后面那几段）：Max-Age 优先，其次 Expires；都没有是会话 cookie。"""
    expires = None
    for a in attrs:
        k, _, v = a.strip().partition("=")
        k = k.strip().lower()
        if k == "max-age":
            try:
                return now() + int(v)
            except ValueError:
                pass
        elif k == "expires":
            try:
                expires = int(email.utils.parsedate_to_datetime(v.strip()).timestamp())
            except (TypeError, ValueError):
                pass
    return expires


def set_cookies(headers) -> dict:
    """响应头里的 Set-Cookie：名字 → (值, 到期时间)。"""
    got = {}
    for h in headers.get_all("Set-Cookie") or []:
        first, *attrs = h.split(";")
        name, _, value = first.partition("=")
        got[name.strip()] = (value.strip(), cookie_expiry(attrs))
    return got


def sessdata_expires(sessdata: str) -> int | None:
    """B站 SESSDATA 里带着到期时间：解开百分号编码后是「…,到期时间戳,…」。"""
    parts = urllib.parse.unquote(sessdata).split(",")
    try:
        return int(parts[1]) if len(parts) > 1 else None
    except ValueError:
        return None


def info() -> dict:
    """给后台看的：每样凭据现在用的是哪来的（后台 / 运维 / 没有）、什么时候设的、到期和续期时间。不含值。"""
    d = _load()
    secrets = load_secrets()
    out = {}
    for key_id, (name, _) in KEYS.items():
        v = d.get("values", {}).get(key_id)
        if v and v.get("value"):
            out[key_id] = {"source": "admin", "via": "paste", "set_at": v.get("set_at"),
                           **{k: v[k] for k in ("refreshed_at", "expires_at", "expires_estimated") if v.get(k) is not None}}
        else:
            out[key_id] = {"source": "file" if secrets.get(name) else None}
    for name, (key_id, env_name, _, _) in SESSIONS.items():
        s = d.get("sessions", {}).get(name)
        if s and s.get("cookies"):
            out[key_id] = {"source": "admin", "via": s.get("via"), "set_at": s.get("set_at"),
                           **{k: s[k] for k in ("refreshed_at", "expires_at", "expires_estimated", "account") if s.get(k) is not None}}
        else:
            out[key_id] = {"source": "file" if secrets.get(env_name) else None}
    return out
