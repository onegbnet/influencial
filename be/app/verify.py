"""对话窗口里「发邮件」之前的邮箱验证（所有者 2026-12-11 要的），接口进程用：没验证过的地址（不分大小写）要先验证。
这里发一封带链接的信（{mail.verify_base}/<长随机串>，经抓取进程的 Mailgun、以 hi@ 发），访客点开链接就算这个地址存在，
以后用它发邮件不再验证。

存在站点库的 mail_verifications：一次发信一行，库里只存链接里随机串的 sha256；verified_at 非空的地址就是验证过的，一直留着，
没点开的过了有效期就删。信的主题、正文和点开后看到的那句话由前端按访客的界面语言给，访客自己改不了。
链接谁都能让本站往任意地址寄，所以限次数：按地址、按 IP、按整站，每 24 小时（config.json 的 chat.verify_*）。
"""

import hashlib
import html
import re
import secrets

import mail
from common import cfg, now

TTL = 86400
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
EMAIL_MAX = 254
EXPIRED = "链接失效了，请回到网站重新验证。\nThis link has expired. Please verify again on the website."


class BadRequest(Exception):
    pass


class Limited(Exception):
    pass


class SendFailed(Exception):
    pass


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def known(sconn, email: str) -> bool:
    return bool(sconn.execute("SELECT 1 FROM mail_verifications WHERE email = %s AND verified_at IS NOT NULL LIMIT 1",
                              (email.lower(),)).fetchone())


def _address(body: dict) -> str:
    email = body.get("email")
    email = email.strip() if isinstance(email, str) else ""
    if len(email) > EMAIL_MAX or not mail.ADDR_RE.match(email):
        raise BadRequest("Email 的格式不对")
    return email


def _str(body: dict, key: str, limit: int) -> str:
    v = body.get(key)
    if not isinstance(v, str) or not v.strip() or len(v) > limit:
        raise BadRequest(f"缺 {key}")
    return v


def request(sconn, body: dict, send) -> dict:
    """body：email；send 为 true 时发验证信，要带 ip、subject、text（里面的 {link} 换成链接）、done（点开后看到的话）。
    send(to, subject, text) 发不出去抛 SendFailed。回 verified（验证过没有）；刚发了信的回 sent。"""
    email = _address(body)
    if known(sconn, email):
        return {"verified": True}
    if body.get("send") is not True:
        return {"verified": False}
    subject, text, done = _str(body, "subject", 200), _str(body, "text", 2000), _str(body, "done", 500)
    if "{link}" not in text:
        raise BadRequest("缺链接的位置")
    ip = body.get("ip")
    ip = ip[:100] if isinstance(ip, str) else ""
    t = now()
    sconn.execute("DELETE FROM mail_verifications WHERE verified_at IS NULL AND created_at < %s", (t - TTL,))
    r = sconn.execute("SELECT COUNT(*) FILTER (WHERE email = %s) AS a, COUNT(*) FILTER (WHERE ip = %s AND ip <> '') AS i,"
                      " COUNT(*) AS s FROM mail_verifications WHERE created_at >= %s", (email.lower(), ip, t - TTL)).fetchone()
    if (r["a"] >= int(cfg("chat", "verify_per_address")) or r["i"] >= int(cfg("chat", "verify_per_ip"))
            or r["s"] >= int(cfg("chat", "verify_per_site"))):
        raise Limited()
    token = secrets.token_urlsafe(32)
    sconn.execute("INSERT INTO mail_verifications (token_hash, email, ip, done, created_at) VALUES (%s, %s, %s, %s, %s)",
                  (_hash(token), email.lower(), ip, done, t))
    try:
        send(email, subject, text.replace("{link}", f"{cfg('mail', 'verify_base').rstrip('/')}/{token}"))
    except Exception:
        sconn.rollback()
        raise
    sconn.commit()
    return {"verified": False, "sent": True}


def click(sconn, token: str) -> str | None:
    """点开了验证链接：回要给访客看的话；这个站点没有这条链接、或过期了回 None。点第二次照样回。"""
    r = sconn.execute("SELECT done, created_at, verified_at FROM mail_verifications WHERE token_hash = %s", (_hash(token),)).fetchone()
    if not r or (r["verified_at"] is None and r["created_at"] < now() - TTL):
        return None
    if r["verified_at"] is None:
        sconn.execute("UPDATE mail_verifications SET verified_at = %s WHERE token_hash = %s", (now(), _hash(token)))
        sconn.commit()
    return r["done"]


def page(message: str) -> bytes:
    """点开链接看到的那一页。"""
    lines = "".join(f'<p dir="auto">{html.escape(x)}</p>' for x in message.split("\n"))
    return ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta name="color-scheme" content="light dark"><title>{html.escape(str(cfg("instance", "name")))}</title><style>body{{margin:0;min-height:100vh;display:flex;'
            'flex-direction:column;align-items:center;justify-content:center;padding:0 1.25rem;font:1.0625rem/1.7 system-ui,sans-serif;'
            f'text-align:center}}</style></head><body>{lines}</body></html>').encode()
