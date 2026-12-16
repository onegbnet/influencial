"""网站上的对话框（所有者 2026-11-27 要的）在所有者那一头：一个 Telegram 机器人，访客的消息转到所有者的 Telegram，
所有者在 Telegram 里对着那条消息「回复」，回复就送回访客的对话框。访客那边只跟本站打交道，不用 Telegram 帐号。

令牌是所有者在 @BotFather 建机器人时拿到的，在后台「凭据」里填（creds.py 的 telegram-token），只在抓取进程这边。
机器人只认一个人：所有者在后台点「绑定」，这里发一个一次性的暗号（PAIR_TTL 内有效），他在 Telegram 里点开
`t.me/<机器人>?start=<暗号>` 按 Start，机器人收到 `/start <暗号>` 就记下他的会话号（kv 的 telegram:owner，连同当时机器人的号，
换了机器人要重新绑定）；有的客户端不把链接里的暗号带过来，所以还没绑定时直接把暗号发给机器人也行。没绑上的回一句原因。
绑定以后别人发给机器人的消息一概不理。

两个方向：
- 访客→所有者：接口进程收到访客的消息，经内网接口（inbox.py 的 POST /chat/send）叫这里发出去（send），
  发出去的那条在 Telegram 上的号记进 telegram_sent，对上是哪个站点的哪段对话（thread，接口进程给的「站点:对话的随机号」）。
- 所有者→访客：一个线程一直用长轮询（getUpdates）收所有者发给机器人的消息，对着访客那条（或他自己之前回的那条）「回复」的，
  按 telegram_sent / telegram_replies 找到对话，存进 telegram_replies（改了也跟着改），给他那条点个 👌 表示送到了；
  接口进程读这张表，跟站点库里访客那一半合起来给对话框。没对着回复的，提醒他要对着那条回复。
两张表都在数据源库：Telegram 这头是抓取进程的事，接口进程只读；访客的消息在站点库（chat.py）。
"""

import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.request

import psycopg

import creds
import mail
import store
from common import cfg, log, now

JOB = "telegram"
ENV = "TELEGRAM_BOT_TOKEN"
API = "https://api.telegram.org/"
LIMIT = 4 << 20
POLL = 50
PAIR_TTL = 600
# 状态没变时隔多久写一次（接口进程按它判断机器人还在不在收消息，见 chat.READY_WITHIN）。
STATUS_EVERY = 120
RETRY = 30
OK_MARK = "👌"
HINT = "要回给哪位访客，请对着他那条消息「回复」（长按或右滑那条消息），回复会送到他的对话框。"

_lock = threading.Lock()
_pair: dict = {}


class FetchError(Exception):
    pass


class ApiRefused(Exception):
    """Telegram 回了 ok=false。code 是它给的 error_code（401 令牌不对、403 对方没按过 Start 或者屏蔽了机器人、409 有别的在收消息）。"""

    def __init__(self, code: int, description: str):
        super().__init__(f"{code} {description}")
        self.code, self.description = code, description


class NotReady(Exception):
    pass


def call(token: str, method: str, wait: int = 30, **params):
    """调一个机器人接口，params 是接口的参数（getUpdates 自己也有个 timeout），wait 是本地等多久。
    令牌在地址里，出错的说明里只写接口名，不带地址。"""
    return _request(token, method, json.dumps(params).encode(), "application/json", wait)


def upload(token: str, method: str, field: str, filename: str, data: bytes, mime: str, wait: int = 120, **params):
    """带一个文件调接口（sendDocument 这类）：multipart/form-data，文件放在 field 那一项。"""
    boundary = secrets.token_hex(16)
    body = bytearray()
    for k, v in params.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'.encode() + str(v).encode() + b"\r\n"
    fname = " ".join(filename.replace('"', "'").split()) or "file"
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{fname}"\r\n'
             f"Content-Type: {mime}\r\n\r\n").encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return _request(token, method, bytes(body), f"multipart/form-data; boundary={boundary}", wait)


def _request(token: str, method: str, data: bytes, content_type: str, wait: int):
    req = urllib.request.Request(API + f"bot{token}/{method}", data=data, method="POST", headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=wait) as resp:
            data = resp.read(LIMIT + 1)
    except urllib.error.HTTPError as e:
        # 接口出错也回 JSON（ok=false），照样读出原因。
        try:
            data = e.read(LIMIT + 1)
        except OSError:
            raise FetchError(f"{method}：HTTP {e.code}")
        if not data:
            raise FetchError(f"{method}：HTTP {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"{method}：连不上 Telegram（{type(getattr(e, 'reason', None) or e).__name__}）")
    try:
        d = json.loads(data)
    except ValueError:
        raise FetchError(f"{method}：回的不是 JSON")
    if not isinstance(d, dict):
        raise FetchError(f"{method}：回的认不出来")
    if not d.get("ok"):
        raise ApiRefused(int(d.get("error_code") or 0), str(d.get("description") or ""))
    return d.get("result")


def token() -> str:
    return creds.get(ENV)


def _fingerprint(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()[:16]


def bot(conn) -> dict | None:
    """现在这个令牌的机器人（号、用户名），轮询线程每换一次令牌问一次 getMe 记下来。"""
    v = store.kv_get(conn, "telegram:bot")
    return json.loads(v) if v else None


def owner(conn) -> dict | None:
    """绑定的所有者：会话号、名字、绑定时机器人的号。换了机器人就不算绑定了。"""
    v = store.kv_get(conn, "telegram:owner")
    o = json.loads(v) if v else None
    b = bot(conn)
    return o if o and b and o.get("bot_id") == b.get("id") else None


# ---- 绑定 ----

def pair(conn) -> dict:
    """后台点「绑定」：发一个一次性暗号，给出在 Telegram 里打开机器人的地址。"""
    tok = token()
    if not tok:
        raise NotReady("还没填 Telegram 机器人令牌")
    me = call(tok, "getMe")
    _remember_bot(conn, tok, me)
    code = secrets.token_urlsafe(18)
    with _lock:
        _pair.clear()
        _pair.update({"code": code, "expires": now() + PAIR_TTL})
    return {"bot": me.get("username") or "", "code": code, "link": f"https://t.me/{me.get('username')}?start={code}",
            "expires_at": now() + PAIR_TTL}


def _take_pair(code: str) -> str | None:
    """暗号对上了就用掉它、回 None；对不上回原因（回给发来的人、记日志用，不带暗号本身）。"""
    with _lock:
        if not code:
            return "没带绑定暗号"
        if not _pair:
            return "后台还没要过绑定暗号，或者那个已经用过了"
        if _pair.get("code") != code:
            return "暗号不是最新的那个（后台每打开一次「绑定」页就换一个）"
        if _pair.get("expires", 0) < now():
            return "暗号过期了（10 分钟内有效）"
        _pair.clear()
        return None


def _remember_bot(conn, tok: str, me: dict) -> None:
    b = {"id": int(me["id"]), "username": str(me.get("username") or ""), "token": _fingerprint(tok)}
    if bot(conn) != b:
        store.kv_set(conn, "telegram:bot", json.dumps(b, ensure_ascii=False))


# ---- 访客→所有者 ----

def send(conn, thread: str, text: str, mail_to: str = "") -> int:
    """把访客的一条消息发给所有者，记下它在 Telegram 上的号对应哪段对话、回复要不要发邮件（mail_to）。返回那个号。"""
    tok = token()
    o = owner(conn)
    if not tok or not o:
        raise NotReady("Telegram 机器人还没填令牌或还没绑定")
    r = call(tok, "sendMessage", chat_id=o["chat_id"], text=text[:4096], link_preview_options={"is_disabled": True})
    mid = int(r["message_id"])
    conn.execute("INSERT INTO telegram_sent (tg_chat_id, tg_message_id, thread, sent_at, mail_to) VALUES (%s, %s, %s, %s, %s)"
                 " ON CONFLICT DO NOTHING", (o["chat_id"], mid, thread, now(), mail_to))
    conn.commit()
    return mid


# ---- 邮件→所有者（mail.py）----

def send_mail(conn, raw: bytes, envelope_from: str = "") -> int:
    """把一封发到 hi@ 的信转给所有者：正文分几条发，附件一个个作为文件发。每一条开头都带着回信要的信息（mail.reply_link），
    不往库里记任何东西。返回发了几条。拆不出来、验证不过的抛 mail.Refused。"""
    tok = token()
    o = owner(conn)
    if not tok or not o:
        raise NotReady("Telegram 机器人还没填令牌或还没绑定")
    m = mail.parse(raw, envelope_from)
    n = 0
    for text in mail.telegram_parts(m, int(cfg("mail", "max_parts"))):
        call(tok, "sendMessage", chat_id=o["chat_id"], text=text, parse_mode="HTML", link_preview_options={"is_disabled": True})
        n += 1
    for a in m["attachments"]:
        if len(a["data"]) > int(cfg("mail", "max_attachment_bytes")):
            continue
        upload(tok, "sendDocument", "document", a["name"], a["data"], a["mime"], chat_id=o["chat_id"],
               caption=mail.attachment_caption(m, a), parse_mode="HTML")
        n += 1
    return n


# ---- 所有者→访客 ----

def _thread_of(conn, chat_id: int, message_id: int) -> str | None:
    r = conn.execute("SELECT thread FROM telegram_sent WHERE tg_chat_id = %s AND tg_message_id = %s", (chat_id, message_id)).fetchone()
    if r:
        return r["thread"]
    r = conn.execute("SELECT thread FROM telegram_replies WHERE tg_chat_id = %s AND tg_message_id = %s", (chat_id, message_id)).fetchone()
    return r["thread"] if r else None


def handle(conn, tok: str, update: dict) -> None:
    """处理一条更新：绑定、所有者的回复和改动。别人发的不理。"""
    edited = "edited_message" in update
    m = update.get("edited_message") if edited else update.get("message")
    if not isinstance(m, dict):
        return
    chat = m.get("chat") or {}
    if chat.get("type") != "private":
        return
    chat_id, mid = int(chat.get("id") or 0), int(m.get("message_id") or 0)
    text = m.get("text") if isinstance(m.get("text"), str) else None
    o = owner(conn)
    # 绑定：按 Start 发来的「/start 暗号」；有的 Telegram 客户端不把链接里的暗号带过来，所以还没绑定时直接发来暗号也认。
    start = not edited and text is not None and text.startswith("/start")
    if start or (not edited and text is not None and not o):
        code = text[len("/start"):].strip() if start else text.strip()
        why = _take_pair(code)
        if why is None:
            b = bot(conn) or {}
            who = (m.get("from") or {})
            name = " ".join(x for x in (who.get("first_name"), who.get("last_name")) if x) or who.get("username") or ""
            store.kv_set(conn, "telegram:owner", json.dumps({"chat_id": chat_id, "name": name, "bot_id": b.get("id"), "at": now()},
                                                            ensure_ascii=False))
            log(f"telegram: 绑定了所有者的 Telegram（{name}）")
            call(tok, "sendMessage", chat_id=chat_id, text="绑定好了。访客在网站对话框里发的消息会转到这里；" + HINT)
        elif o and o["chat_id"] == chat_id:
            call(tok, "sendMessage", chat_id=chat_id, text=HINT)
        elif not o:
            # 还没绑定：说清楚为什么没绑上，免得按了 Start 没有下文。绑定以后别人发来的一概不回。
            log(f"telegram: 收到一条绑定请求，没绑上：{why}")
            call(tok, "sendMessage", chat_id=chat_id,
                 text=f"没绑上：{why}。请在网站后台「凭据」里再点一次「绑定」，用新出来的按钮打开这里按 Start；"
                      "按了还是没回「绑定好了」，就把那一页上的绑定暗号直接发到这里。")
        return
    if not o or o["chat_id"] != chat_id:
        return
    if edited:
        if text is not None:
            conn.execute("UPDATE telegram_replies SET text = %s, edited_at = %s WHERE tg_chat_id = %s AND tg_message_id = %s",
                         (text, now(), chat_id, mid))
            conn.commit()
        return
    to = m.get("reply_to_message") or {}
    thread = _thread_of(conn, chat_id, int(to.get("message_id") or 0)) if to else None
    if not thread:
        info = mail.reply_info(to) if to and (to.get("from") or {}).get("id") == (bot(conn) or {}).get("id") else None
        if info:
            _reply_mail(tok, chat_id, mid, text, info)
            return
        call(tok, "sendMessage", chat_id=chat_id, text=HINT, reply_parameters={"message_id": mid, "allow_sending_without_reply": True})
        return
    if not text:
        call(tok, "sendMessage", chat_id=chat_id, text="对话框只能收文字，这条没送出去。",
             reply_parameters={"message_id": mid, "allow_sending_without_reply": True})
        return
    new = conn.execute("INSERT INTO telegram_replies (thread, tg_chat_id, tg_message_id, text, created_at) VALUES (%s, %s, %s, %s, %s)"
                       " ON CONFLICT (tg_chat_id, tg_message_id) DO NOTHING",
                       (thread, chat_id, mid, text, int(m.get("date") or now()))).rowcount
    mail_to = _mail_to(conn, chat_id, int(to.get("message_id") or 0), thread)
    conn.commit()
    # 访客要邮件回复的：回在对话框里，同时发一封信；👌 等信发出去了才点。同一条更新再来一次不重发。
    if new and mail_to:
        _reply_mail(tok, chat_id, mid, text, {"to": mail_to, "subject": mail.site_subject(), "message_id": "", "references": ""})
        return
    try:
        call(tok, "setMessageReaction", chat_id=chat_id, message_id=mid, reaction=[{"type": "emoji", "emoji": OK_MARK}])
    except (ApiRefused, FetchError):
        pass


def _mail_to(conn, chat_id: int, message_id: int, thread: str) -> str:
    """这条回复要不要发邮件、发到哪：看被回复的那条访客消息；对着自己之前的回复接着说的，看这段对话最近一条访客消息。"""
    r = conn.execute("SELECT mail_to FROM telegram_sent WHERE tg_chat_id = %s AND tg_message_id = %s", (chat_id, message_id)).fetchone()
    if not r:
        r = conn.execute("SELECT mail_to FROM telegram_sent WHERE thread = %s ORDER BY tg_message_id DESC LIMIT 1", (thread,)).fetchone()
    return r["mail_to"] if r else ""


def _reply_mail(tok: str, chat_id: int, mid: int, text: str | None, info: dict) -> None:
    """所有者对着转过来的邮件、或要邮件回复的对话消息回复：以 hi@ 回一封信。成了点个 👌，没成回一句原因。回出去的信改不了，所以改动（edited_message）不管。"""
    where = {"message_id": mid, "allow_sending_without_reply": True}
    if not text or not text.strip():
        call(tok, "sendMessage", chat_id=chat_id, text="回邮件只能写文字，这条没发出去。", reply_parameters=where)
        return
    try:
        mail.send_reply(info, text)
    except mail.SendError as e:
        call(tok, "sendMessage", chat_id=chat_id, text=f"邮件没发出去：{e}", reply_parameters=where)
        return
    log("telegram: 所有者回了一封邮件")
    try:
        call(tok, "setMessageReaction", chat_id=chat_id, message_id=mid, reaction=[{"type": "emoji", "emoji": OK_MARK}])
    except (ApiRefused, FetchError):
        pass


# ---- 轮询线程 ----

class Poller:
    def __init__(self):
        self.conn = None
        self.fingerprint = None
        self.last = (None, None, 0)

    def report(self, state: str, message: str, force: bool = False) -> None:
        if force or (state, message) != self.last[:2] or now() - self.last[2] >= STATUS_EVERY:
            store.set_status(self.conn, JOB, state, message)
            if (state, message) != self.last[:2]:
                log(f"telegram: [{state}] {message}")
            self.last = (state, message, now())

    def once(self) -> float:
        """收一轮消息。返回下一轮前要等几秒（长轮询本身就等着，正常是 0）。"""
        if self.conn is None or self.conn.closed:
            self.conn = store.connect()
        tok = token()
        if not tok:
            self.fingerprint = None
            self.report("no_secret", "还没填 Telegram 机器人令牌：在后台「凭据」里填")
            return RETRY
        try:
            if self.fingerprint != _fingerprint(tok):
                _remember_bot(self.conn, tok, call(tok, "getMe"))
                self.fingerprint = _fingerprint(tok)
            offset = int(store.kv_get(self.conn, "telegram:offset", "0"))
            # 读完就结束事务：下面一等几十秒，不能开着事务占着锁。
            self.conn.commit()
            # 长轮询：Telegram 最多等 POLL 秒，有新消息马上回；本地等得比它久。
            updates = call(tok, "getUpdates", wait=POLL + 20, offset=offset, timeout=POLL, allowed_updates=["message", "edited_message"])
            for u in updates or []:
                try:
                    handle(self.conn, tok, u)
                except (ApiRefused, FetchError) as e:
                    # 回提示、点 👌 没成不要紧，这条更新照样算处理过了，不然会一直重来。
                    log(f"telegram: 处理一条消息时 Telegram 没接：{e}")
                offset = max(offset, int(u.get("update_id") or 0) + 1)
                store.kv_set(self.conn, "telegram:offset", offset)
        except ApiRefused as e:
            self.fingerprint = None if e.code == 401 else self.fingerprint
            if e.code == 401:
                self.report("auth_invalid", "Telegram 说令牌不对：在 @BotFather 里看一下，重新填")
                return 300
            if e.code == 409:
                # 有 webhook 就收不了 getUpdates：去掉它（这个机器人只给对话框用）。还冲突就是别处在用同一个令牌收消息。
                try:
                    call(tok, "deleteWebhook")
                except (ApiRefused, FetchError):
                    pass
                self.report("error", "别处也在用这个机器人令牌收消息（Telegram 回 409）：一个令牌只能给这里用")
                return RETRY
            self.report("error", f"Telegram 拒绝了：{e.code} {e.description}"[:300])
            return RETRY
        except FetchError as e:
            self.report("error", str(e))
            return RETRY
        b = bot(self.conn) or {}
        if owner(self.conn):
            self.report("ok", f"@{b.get('username')} 在收消息，已绑定")
        else:
            self.report("need_login", f"@{b.get('username')} 还没绑定你的 Telegram：在后台「凭据」里点「绑定」")
        return 0

    def run(self) -> None:
        while True:
            try:
                wait = self.once()
                # 这一轮里只读没写的话事务还开着：睡之前结束它。
                if self.conn is not None and not self.conn.closed:
                    self.conn.commit()
            except psycopg.OperationalError as e:
                log(f"telegram: PG 连接出错，{RETRY} 秒后重连：{type(e).__name__}")
                try:
                    if self.conn is not None:
                        self.conn.close()
                except psycopg.Error:
                    pass
                self.conn = None
                wait = RETRY
            except Exception as e:
                # 只记类型：说明里可能带着消息内容。
                log(f"telegram: 未预期的错误 {type(e).__name__}")
                try:
                    if self.conn is not None and not self.conn.closed:
                        self.conn.rollback()
                        self.report("error", f"未预期的错误：{type(e).__name__}")
                except psycopg.Error:
                    self.conn = None
                wait = RETRY
            if wait:
                time.sleep(wait)


def start() -> threading.Thread:
    t = threading.Thread(target=Poller().run, name="telegram", daemon=True)
    t.start()
    return t
