"""网站上的对话框（所有者 2026-11-27 要的）访客这一半，接口进程用。访客在本站的对话框里打字，不用 Telegram 帐号；
消息经抓取进程的机器人转到所有者的 Telegram（telegram.py），所有者在那边回复。不分地区（所有者定的）。
开始一段对话时可以留名字和 Email（所有者 2026-11-28 要的，都不强制），连同第一条消息一起发来；之后的消息不用再填。
对话窗口里的「发邮件」（所有者 2026-12-11 要的）也是对话里的一条消息，区别只是 Email 必填且要验证过（verify.py）、所有者的回复同时发邮件到这个地址（telegram.py）。

对话存在站点库（正式站、预览站各存各的）：chat_conversations 一段对话一行（访客留的名字、Email 也在这里），访客浏览器的
cookie 里放着它的暗号（前端发的，只有服务端读得到；库里只存暗号的 sha256），chat_messages 是访客的每条消息。所有者的回复在数据源库的
telegram_replies（抓取进程写），按「站点:对话的随机号」（thread）对上；这里两边合起来按时间排给对话框。
对上用随机号、不用流水号：站点库可以清空重来（预览站常这样），流水号会从头再数，旧对话的回复不能落到新对话里。
防骚扰只做限频（所有者定的）：按 IP 每分钟、每天，加整个站点每天的上限，数在 config.json 的 chat 里。
消息先转给所有者，转成了才存；转不出去就整条作废、告诉访客没发出去，不留「存了但没转」的。
"""

import hashlib
import re
import secrets

import mail
import store
import telegram
import verify
from common import cfg, now

# 抓取进程的机器人线程至少每两分钟写一次状态（telegram.STATUS_EVERY）；十分钟没写就当它停了，对话框不出现。
READY_WITHIN = 600
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,100}$")
NAME_MAX = 50
EMAIL_MAX = 254
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
SITE_LABEL = {"preview": "预览站"}


class BadMessage(Exception):
    pass


class Limited(Exception):
    pass


class NotFound(Exception):
    pass


class Unverified(Exception):
    pass


class ForwardFailed(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(code)
        self.code, self.message = code, message


def ready(conn) -> bool:
    """对话框能不能用：机器人填了令牌、绑定了所有者、最近还在收消息（这几样抓取进程合在 telegram 的状态里：只有都成了才是 ok）。"""
    st = store.job_statuses(conn).get("telegram") or {}
    return st.get("state") == "ok" and int(st.get("at") or 0) >= now() - READY_WITHIN


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _find(sconn, token) -> dict | None:
    if not isinstance(token, str) or not TOKEN_RE.match(token):
        return None
    return sconn.execute("SELECT id, thread, name, email FROM chat_conversations WHERE token_hash = %s", (_hash(token),)).fetchone()


def messages(conn, sconn, site: str, conv: dict) -> list[dict]:
    """一段对话：访客的消息（me）和所有者的回复（owner），按时间排，只给最近 chat.history 条。同一秒里访客的在前。"""
    n = int(cfg("chat", "history"))
    mine = sconn.execute("SELECT id, text, created_at FROM chat_messages WHERE conversation_id = %s ORDER BY id DESC LIMIT %s",
                         (conv["id"], n)).fetchall()
    theirs = conn.execute("SELECT id, text, created_at FROM telegram_replies WHERE thread = %s ORDER BY id DESC LIMIT %s",
                          (f"{site}:{conv['thread']}", n)).fetchall()
    items = [((r["created_at"], 0, r["id"]), {"from": "me", "text": r["text"], "at": r["created_at"]}) for r in mine]
    items += [((r["created_at"], 1, r["id"]), {"from": "owner", "text": r["text"], "at": r["created_at"]}) for r in theirs]
    return [m for _, m in sorted(items, key=lambda x: x[0])][-n:]


def get(conn, sconn, site: str, token) -> dict:
    conv = _find(sconn, token)
    if conv is None:
        raise NotFound()
    return {"started": True, "messages": messages(conn, sconn, site, conv)}


def _str(body: dict, key: str, limit: int) -> str:
    v = body.get(key)
    return v.strip()[:limit] if isinstance(v, str) else ""


def _check_limits(sconn, ip: str) -> None:
    t = now()
    if ip:
        r = sconn.execute("SELECT COUNT(*) FILTER (WHERE created_at >= %s) AS m, COUNT(*) AS d FROM chat_messages"
                          " WHERE ip = %s AND created_at >= %s", (t - 60, ip, t - 86400)).fetchone()
        if r["m"] >= int(cfg("chat", "per_minute")) or r["d"] >= int(cfg("chat", "per_day")):
            raise Limited()
    r = sconn.execute("SELECT COUNT(*) AS n FROM chat_messages WHERE created_at >= %s", (t - 86400,)).fetchone()
    if r["n"] >= int(cfg("chat", "site_per_day")):
        raise Limited()


def _identity(body: dict) -> tuple[str, str]:
    """开始对话时留的名字和 Email，都可以不填（所有者定的）：名字里的空白并成一个空格；Email 填了就要像个地址
    （拿它回复访客，格式不对的留着没用），只看格式，不发信核对。"""
    name = body.get("name")
    name = " ".join(name.split()) if isinstance(name, str) else ""
    if len(name) > NAME_MAX:
        raise BadMessage(f"名字不能超过 {NAME_MAX} 个字")
    email = body.get("email")
    email = email.strip() if isinstance(email, str) else ""
    if email and (len(email) > EMAIL_MAX or not EMAIL_RE.match(email)):
        raise BadMessage("Email 的格式不对")
    return name, email


def post(conn, sconn, site: str, body: dict, forward) -> dict:
    """访客发一条消息。body：token（cookie 里的对话暗号，没有或对不上就开一段新对话，这时可以带 name、email）、text、
    page（在看的那一页）、ip、place（地区，前端按 Cloudflare 给的国家写成中文）、mail（true 是要邮件回复，这时 email 必填，
    接着原对话发的也要带）。forward(thread, 给所有者看的那段字, 回复要发到的邮箱或空串) 把它转出去，
    返回 Telegram 上的号，转不出去抛 ForwardFailed。返回 token（新开的对话才有，前端写进 cookie）和整段对话。"""
    text = body.get("text")
    if not isinstance(text, str):
        raise BadMessage("消息要是文字")
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise BadMessage("消息是空的")
    if len(text) > int(cfg("chat", "max_chars")):
        raise BadMessage(f"消息不能超过 {cfg('chat', 'max_chars')} 个字")
    page = _str(body, "page", 300)
    page = page if page.startswith("/") and not page.startswith("//") else ""
    ip, place = _str(body, "ip", 100), _str(body, "place", 100)
    conv = _find(sconn, body.get("token"))
    wants_mail = body.get("mail") is True
    identity = _identity(body) if conv is None or wants_mail else None
    if wants_mail:
        if not identity[1]:
            raise BadMessage("发邮件要填 Email")
        # 回信要用这个地址，按发信那头认的格式核。
        if not mail.ADDR_RE.match(identity[1]):
            raise BadMessage("Email 的格式不对")
        if not verify.known(sconn, identity[1]):
            raise Unverified()
    _check_limits(sconn, ip)
    new_token = None
    t = now()
    if conv is None:
        new_token = secrets.token_urlsafe(32)
        conv = sconn.execute("INSERT INTO chat_conversations (token_hash, thread, name, email, created_at, last_at)"
                             " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, thread, name, email",
                             (_hash(new_token), secrets.token_hex(12), *identity, t, t)).fetchone()
    elif wants_mail:
        conv = sconn.execute("UPDATE chat_conversations SET name = COALESCE(NULLIF(%s, ''), name), email = %s WHERE id = %s"
                             " RETURNING id, thread, name, email", (*identity, conv["id"])).fetchone()
    mid = sconn.execute("INSERT INTO chat_messages (conversation_id, created_at, text, page, ip, place) VALUES (%s, %s, %s, %s, %s, %s)"
                        " RETURNING id", (conv["id"], t, text, page, ip, place)).fetchone()["id"]
    # 给所有者看的：对话的流水号（同一段对话的几条好认）、访客的名字和 Email、地区、在看的那一页，预览站标出来。
    who = " ".join(x for x in (conv["name"], f"<{conv['email']}>" if conv["email"] else "") if x)
    head = " · ".join(x for x in (f"#{conv['id']}", who, place, page, SITE_LABEL.get(site, "")) if x)
    try:
        if wants_mail:
            head += "\n✉️ 回复会同时发邮件给对方"
        tg = forward(f"{site}:{conv['thread']}", f"{head}\n\n{text}", conv["email"] if wants_mail else "")
    except Exception:
        sconn.rollback()
        raise
    sconn.execute("UPDATE chat_messages SET tg_message_id = %s WHERE id = %s", (tg, mid))
    sconn.execute("UPDATE chat_conversations SET last_at = %s WHERE id = %s", (t, conv["id"]))
    sconn.commit()
    return {"token": new_token, "messages": messages(conn, sconn, site, conv)}


def status(conn, sconn) -> dict:
    """后台仪表盘看的：机器人和绑定（数据源库 kv，抓取进程写的），这个站点的对话数、近 24 小时的消息数。"""
    b = telegram.bot(conn)
    o = telegram.owner(conn)
    r = sconn.execute("SELECT (SELECT COUNT(*) FROM chat_conversations) AS c,"
                      " (SELECT COUNT(*) FROM chat_messages WHERE created_at >= %s) AS d", (now() - 86400,)).fetchone()
    return {"bot": (b or {}).get("username") or None, "bound": bool(o), "owner": (o or {}).get("name") or None, "ready": ready(conn),
            "conversations": r["c"], "last_24h": r["d"]}
