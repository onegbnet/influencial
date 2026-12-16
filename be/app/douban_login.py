"""豆瓣网页登录的保活（任务 douban_login）。

作品栏要列全部作品，得带所有者豆瓣网页登录的 cookie（dbcl2）去取「全部作品」网页（douban.py）；这份 cookie 由所有者在后台「凭据」里填（creds.py）。
dbcl2 登录后一个月到期（2026-11-04 那次登录，浏览器里记的到期正好是 30 天后）。这个任务每天带着存下的整套 cookie 打开一次豆瓣首页，
Set-Cookie 里发回来的都存下换上（dbcl2 换发了就记下新的到期时间），再看页面上有没有登录后才有的账号菜单（nav-user-account），确认还登录着。
豆瓣会不会在到期前换发 dbcl2 要实测，状态里写明这一次换没换。dbcl2 的值里不带签发时间：没换发时到期时间沿用记下的；
后台粘贴的不知道到期时间，按粘贴的时候加 30 天推算（提示里是登录完马上复制）。离到期不到 7 天还没换发，就报 need_login 让所有者重新填。
没登录了（首页上没有账号菜单，豆瓣同时发回一个删掉 dbcl2 的 Set-Cookie）记 auth_invalid；被转去 sec.douban.com 的验证、连不上，这一轮停下记 error。
日志和状态里只写 cookie 的名字，不写值。
"""

import http.client
import time
import urllib.error
import urllib.parse
import urllib.request

import creds
from common import beijing_day, cfg, log, now, user_agent
from store import set_status

JOB = "douban_login"
SESSION = "douban"
HOME = "https://www.douban.com/"
# 首页上登录以后才有的账号菜单。
LOGGED_IN = b"nav-user-account"
LIMIT = 4 << 20
RETRY = 3600
RECONNECT_PAUSE = 3
# dbcl2 的有效期（登录后 30 天）和提前多久提醒重新填。
LIFETIME = 30 * 86400
WARN_BEFORE = 7 * 86400


class FetchError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_no_redirect = urllib.request.build_opener(_NoRedirect)


def every() -> int:
    return cfg(JOB, "every_seconds")


def _open(cookies: dict) -> tuple[int, str, bytes, dict]:
    """带着 cookie 打开豆瓣首页，不跟跳转。返回 (状态码, 跳转去的地址, 响应体, Set-Cookie)。连不上、传到一半断掉的停一下再试一次。"""
    headers = {"User-Agent": user_agent(), "Accept": "text/html", "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}
    for attempt in range(2):
        try:
            try:
                with _no_redirect.open(urllib.request.Request(HOME, headers=headers), timeout=30) as resp:
                    status, raw, hdrs = resp.status, resp.read(LIMIT + 1), resp.headers
            except urllib.error.HTTPError as e:
                status, raw, hdrs = e.code, e.read(LIMIT + 1), e.headers
            return status, hdrs.get("Location") or "", raw, creds.set_cookies(hdrs)
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
            if attempt:
                raise FetchError(f"连不上（{e}）")
            time.sleep(RECONNECT_PAUSE)
    raise AssertionError("unreachable")


_last_state = None


def _report(conn, state: str, message: str) -> None:
    global _last_state
    set_status(conn, JOB, state, message)
    if (state, message) != _last_state:
        log(f"{JOB}: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    cookies = creds.cookies(SESSION)
    if not cookies.get("dbcl2"):
        _report(conn, "no_secret", "还没有豆瓣网页的登录 cookie（dbcl2）：要所有者在后台「凭据」里填")
        return None
    s = creds.session(SESSION) or {}
    try:
        status, location, body, got = _open(cookies)
    except FetchError as e:
        _report(conn, "error", f"没续上：{e}")
        return RETRY
    if 300 <= status < 400:
        host = urllib.parse.urlsplit(location).hostname
        _report(conn, "error", f"豆瓣首页把请求转去了 {host or '别处'}（HTTP {status}），这一轮停下")
        return RETRY
    if status != 200:
        _report(conn, "error", f"豆瓣首页回 HTTP {status}，这一轮停下")
        return RETRY
    if LOGGED_IN not in body:
        _report(conn, "auth_invalid", "豆瓣网页的登录失效了（首页上没有登录后的账号菜单）：要所有者重新登录豆瓣、在后台「凭据」里填新的 dbcl2")
        return None
    merged = dict(cookies)
    changed: list[str] = []
    new_expiry = None
    for name, (value, exp) in got.items():
        # 空值或已经过期的是豆瓣要删这个 cookie：不跟着删，登录还在不在上面已经看过了。
        if not value or value == '""' or (exp is not None and exp <= now()) or len(value) > creds.MAX_VALUE:
            continue
        if merged.get(name) != value and name not in changed:
            changed.append(name)
        merged[name] = value
        if name == "dbcl2" and exp:
            new_expiry = exp
    renewed = "dbcl2" in changed
    # 到期时间：换发了且带了到期的用它，没带就从现在推算；没换发沿用记下的，没记过（后台粘贴的）从粘贴的时候推算。
    if renewed:
        expires, estimated = (new_expiry, False) if new_expiry else (now() + LIFETIME, True)
    elif s.get("expires_at"):
        expires, estimated = s["expires_at"], bool(s.get("expires_estimated"))
    else:
        expires, estimated = (s.get("set_at") or now()) + LIFETIME, True
    if changed or expires != s.get("expires_at"):
        creds.put_session(SESSION, {**s, "cookies": merged, "via": "refresh" if renewed else (s.get("via") or "paste"),
                                    "expires_at": expires, "expires_estimated": estimated,
                                    **({"refreshed_at": now()} if renewed else {})})
    until = f"到期{'约' if estimated else ''} {beijing_day(expires)}" + ("，按一个月推算" if estimated else "")
    others = [n for n in changed if n != "dbcl2"]
    tail = f"；另外换上了 {'、'.join(sorted(others))}" if others else ""
    if renewed:
        _report(conn, "ok", f"登录有效，豆瓣这次换发了新的 dbcl2，{until}{tail}")
    elif expires - now() < WARN_BEFORE:
        _report(conn, "need_login", f"登录还有效，但 dbcl2 快到期了（{until}），豆瓣一直没换发：要所有者重新登录豆瓣、在后台「凭据」里填新的{tail}")
    else:
        _report(conn, "ok", f"登录有效，豆瓣这次没换发 dbcl2（{until}）{tail}")
    return None
