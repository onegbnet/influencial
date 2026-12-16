"""Instagram 令牌的保活（任务 instagram_login）。

「Instagram 登录」的令牌（`IG` 开头）见下；商务后台系统用户的令牌（`EAA` 开头）不能自动刷新，这里只每天验证一次、有没有分配账号，
到期日由所有者生成时选的有效期定（程序读不到），失效时报 auth_invalid 让所有者重新生成。

长期用户令牌有效期 60 天，满 24 小时以后、没过期时可以免登录刷新（`refresh_access_token`），每次刷新再给 60 天。
所有者在后台「凭据」里粘贴一次，这个任务每天刷新一次、把新令牌存回（creds.put_value），再问一次 `/me` 确认令牌还有效、记下账号名。
令牌太新（没满 24 小时）时不刷新，只验证；这时到期时间是按粘贴那天加 60 天推算的。刷新失败而令牌离到期不到 7 天，
报 need_login 让所有者重新生成，不等它真过期（过了期就刷新不了，只能重新授权）。令牌不进日志和状态。
"""

import time
import urllib.parse

import creds
from common import cfg, log, now
from instagram import API, AuthError, FetchError, account, get_json, uses_instagram_login
from store import set_status

JOB = "instagram_login"
KEY = "instagram-token"
RETRY = 3600
LIFETIME = 60 * 86400
MIN_AGE = 24 * 3600
WARN_BEFORE = 7 * 86400


def every() -> int:
    return cfg(JOB, "every_seconds")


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
    info = creds.value_info(KEY)
    if not info:
        # 令牌只在 运维 的凭证文件里（或根本没有）：没地方存刷新后的，不刷新。
        _report(conn, "no_secret", "后台「凭据」里还没有 Instagram 的令牌：要所有者填")
        return None
    token = info["value"]
    if not uses_instagram_login(token):
        try:
            _, name = account(token)
        except AuthError as e:
            _report(conn, "auth_invalid", f"Instagram 令牌失效了（{e}）：要所有者在 Meta 商务后台重新生成系统用户的令牌、在后台「凭据」里填")
            return None
        except FetchError as e:
            _report(conn, "error", f"没验证上：{e}")
            return RETRY
        _report(conn, "ok", f"令牌有效（账号 @{name}）；系统用户的令牌不能自动刷新，到期日看生成时选的有效期，到期前要所有者重新生成")
        return None
    set_at = info.get("refreshed_at") or info.get("set_at") or now()
    expires, estimated = info.get("expires_at"), bool(info.get("expires_estimated", True))
    if not expires:
        expires, estimated = (info.get("set_at") or now()) + LIFETIME, True
    refreshed = False
    refresh_error = ""
    if now() - set_at >= MIN_AGE:
        try:
            d = get_json(API + "refresh_access_token?" + urllib.parse.urlencode({"grant_type": "ig_refresh_token", "access_token": token}))
            new = d.get("access_token")
            if not new or not isinstance(d.get("expires_in"), int):
                raise FetchError("刷新的回复里没有新令牌和有效期")
            token, expires, estimated, refreshed = new, now() + d["expires_in"], False, True
            creds.put_value(KEY, token, expires_at=expires, refreshed_at=now())
        except AuthError as e:
            _report(conn, "auth_invalid", f"Instagram 令牌失效了（{e}）：要所有者在 Meta 开发者后台重新生成、在后台「凭据」里填")
            return None
        except FetchError as e:
            refresh_error = str(e)
    try:
        me = get_json(API + "me?" + urllib.parse.urlencode({"fields": "user_id,username", "access_token": token}))
    except AuthError as e:
        _report(conn, "auth_invalid", f"Instagram 令牌失效了（{e}）：要所有者在 Meta 开发者后台重新生成、在后台「凭据」里填")
        return None
    except FetchError as e:
        _report(conn, "error", f"没验证上：{e}")
        return RETRY
    until = f"到期{'约' if estimated else ''} {_day(expires)}"
    who = f"账号 @{me.get('username') or me.get('user_id') or '不详'}"
    if refresh_error:
        if expires - now() < WARN_BEFORE:
            _report(conn, "need_login", f"令牌还有效（{who}，{until}），但刷新一直失败（{refresh_error}）：要所有者重新生成令牌、在后台「凭据」里填")
        else:
            _report(conn, "error", f"令牌还有效（{who}，{until}），这一轮刷新没成：{refresh_error}")
        return RETRY
    _report(conn, "ok", f"令牌有效（{who}），{'这次刷新了，' if refreshed else '令牌还不到 24 小时，没刷新，'}{until}")
    return None
