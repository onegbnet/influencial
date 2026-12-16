"""测对话框：抓取进程这边的 Telegram 机器人（telegram.py：绑定、转发访客留言、收所有者的回复和改动、别人发的不理、出错的状态），
用本机起的假 Telegram 接口；再测接口进程那一半（chat.py 和 api.py 的 /v1/chat/ready、/v1/admin/chat：存对话、限频、转不出去整条作废、
站点之间分开），经真的内网接口（inbox.py）转话。不联网（数据库用 PG 测试库）。用法：python3 be/test/test_chat.py"""

import json, os, sys, threading, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))


def write_config():
    json.dump(config, open(common.CONFIG_FILE, "w"))


write_config()
import api, chat, creds, inbox, store, telegram

TOKEN = "4242:test-token"
state = {"updates": [], "next_id": 100, "fail_send": None, "conflict": False}
sent, reactions, calls = [], [], []


def upd(m: dict, edited: bool = False) -> None:
    state["update_id"] = state.get("update_id", 1000) + 1
    state["updates"].append({"update_id": state["update_id"], ("edited_message" if edited else "message"): m})


def msg(chat_id: int, mid: int, text: str | None = None, reply_to: int | None = None, **kw) -> dict:
    m = {"message_id": mid, "date": common.now(), "chat": {"id": chat_id, "type": kw.get("type", "private")},
         "from": {"id": chat_id, "first_name": kw.get("name", "Gao")}}
    if text is not None:
        m["text"] = text
    if reply_to:
        m["reply_to_message"] = {"message_id": reply_to}
    return m


class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        tok, _, method = self.path.lstrip("/").partition("/")
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        calls.append((method, body))
        if tok != f"bot{TOKEN}":
            return self._json(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
        if method == "getMe":
            return self._json(200, {"ok": True, "result": {"id": 42, "is_bot": True, "username": "test_bot"}})
        if method == "getUpdates":
            if state["conflict"]:
                return self._json(409, {"ok": False, "error_code": 409, "description": "Conflict: terminated by other getUpdates request"})
            got = [u for u in state["updates"] if u["update_id"] >= body.get("offset", 0)]
            state["updates"] = got
            return self._json(200, {"ok": True, "result": got})
        if method == "sendMessage":
            if state["fail_send"]:
                return self._json(403, {"ok": False, "error_code": 403, "description": state["fail_send"]})
            state["next_id"] += 1
            sent.append({**body, "message_id": state["next_id"]})
            return self._json(200, {"ok": True, "result": {"message_id": state["next_id"]}})
        if method == "setMessageReaction":
            reactions.append(body)
            return self._json(200, {"ok": True, "result": True})
        if method == "deleteWebhook":
            return self._json(200, {"ok": True, "result": True})
        return self._json(404, {"ok": False, "error_code": 404, "description": "Not Found"})

    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=fake.serve_forever, daemon=True).start()
telegram.API = f"http://127.0.0.1:{fake.server_address[1]}/"
conn = store.connect(init=True)
(env.data / "secrets").mkdir(exist_ok=True)
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.write_text("")
poller = telegram.Poller()


def status():
    return store.job_statuses(conn).get("telegram") or {}


def texts_to(chat_id):
    return [s["text"] for s in sent if s["chat_id"] == chat_id]


# ---- 没填令牌 ----
ok(poller.once() == telegram.RETRY and status()["state"] == "no_secret" and not calls, "no token -> no_secret, Telegram not called")
ok(not chat.ready(conn), "not ready without a token")
try:
    telegram.pair(conn)
    ok(False, "pair without a token refused")
except telegram.NotReady:
    ok(True, "pair without a token refused")

# ---- 填了令牌、还没绑定 ----
ok(creds.set_value("telegram-token", TOKEN) == ("telegram",) and creds.get("TELEGRAM_BOT_TOKEN") == TOKEN, "token saved through creds")
ok(poller.once() == 0 and status()["state"] == "need_login" and "@test_bot" in status()["message"], f"token but not bound -> need_login: {status()}")
ok(telegram.bot(conn)["username"] == "test_bot" and TOKEN not in json.dumps(telegram.bot(conn)), "bot remembered without the token")
ok(not chat.ready(conn), "not ready until bound")

# ---- 绑定：暗号对的那个才算；还没绑定时没绑上的回一句原因 ----
p = telegram.pair(conn)
code = p["link"].rsplit("=", 1)[1]
ok(p["bot"] == "test_bot" and p["link"] == f"https://t.me/test_bot?start={code}" and p["code"] == code and len(code) >= 20,
   f"pair link: {p}")
upd(msg(555, 1, "/start wrong"))
upd(msg(555, 2, "/start"))
poller.once()
ok(telegram.owner(conn) is None and len(texts_to(555)) == 2 and all(t.startswith("没绑上") for t in texts_to(555))
   and "不是最新" in texts_to(555)[0] and "没带" in texts_to(555)[1], f"wrong or missing code: not bound, told why: {texts_to(555)}")
p2 = telegram.pair(conn)
upd(msg(555, 3, f"/start {code}"))
poller.once()
ok(telegram.owner(conn) is None and "不是最新" in texts_to(555)[-1], "an older code no longer works once a new one is issued")
telegram._pair["expires"] = 0
upd(msg(555, 4, f"/start {p2['code']}"))
poller.once()
ok(telegram.owner(conn) is None and "过期" in texts_to(555)[-1], "expired code refused")
p3 = telegram.pair(conn)
upd(msg(888, 5, f"  {p3['code']}\n", name="Bare"))
poller.once()
o = telegram.owner(conn)
ok(o and o["chat_id"] == 888 and texts_to(888)[-1].startswith("绑定好了"), "client that drops the start parameter: sending the bare code binds")
store.kv_del(conn, "telegram:owner")
p4 = telegram.pair(conn)
upd(msg(777, 6, f"/start {p4['code']}", name="Bo"))
poller.once()
o = telegram.owner(conn)
ok(o and o["chat_id"] == 777 and o["name"] == "Bo" and texts_to(777) and texts_to(777)[-1].startswith("绑定好了"), f"owner bound: {o}")
ok(status()["state"] == "ok" and chat.ready(conn), "bound -> ok -> ready")
n555 = len(texts_to(555))
upd(msg(555, 7, f"/start {p4['code']}"))
upd(msg(555, 8, "hello bot"))
poller.once()
ok(telegram.owner(conn)["chat_id"] == 777 and len(texts_to(555)) == n555, "a code works only once; strangers ignored after binding, no reply")
ok(int(store.kv_get(conn, "telegram:offset")) == state["update_id"] + 1, "offset kept in kv: next update after the last handled")

# ---- 访客→所有者，所有者回复 ----
mid = telegram.send(conn, "preview:abababababababababababab", "#1 · 美国 · /photo/1 · 预览站\n\n你好")
ok(sent[-1]["chat_id"] == 777 and sent[-1]["text"].endswith("你好") and sent[-1]["link_preview_options"] == {"is_disabled": True}, "forwarded to the owner")
ok(conn.execute("SELECT thread FROM telegram_sent WHERE tg_chat_id = 777 AND tg_message_id = %s", (mid,)).fetchone()["thread"] == "preview:abababababababababababab",
   "sent message mapped to its thread")
upd(msg(777, 10, "你好，欢迎", reply_to=mid))
poller.once()
r = conn.execute("SELECT * FROM telegram_replies WHERE tg_message_id = 10").fetchone()
ok(r and r["thread"] == "preview:abababababababababababab" and r["text"] == "你好，欢迎", "owner's reply stored under the thread")
ok(reactions and reactions[-1]["message_id"] == 10 and reactions[-1]["reaction"][0]["emoji"] == telegram.OK_MARK, "owner's reply marked as delivered")
upd(msg(777, 11, "补一句", reply_to=10))
poller.once()
ok(conn.execute("SELECT thread FROM telegram_replies WHERE tg_message_id = 11").fetchone()["thread"] == "preview:abababababababababababab", "replying to own reply goes to the same thread")
n_before = len(texts_to(777))
upd(msg(777, 12, "没对着回复"))
poller.once()
ok(len(texts_to(777)) == n_before + 1 and texts_to(777)[-1] == telegram.HINT and sent[-1]["reply_parameters"]["message_id"] == 12,
   "a message that isn't a reply gets the hint")
ok(conn.execute("SELECT COUNT(*) AS n FROM telegram_replies WHERE tg_message_id = 12").fetchone()["n"] == 0, "and isn't stored")
upd(msg(777, 13, None, reply_to=mid))
poller.once()
ok("只能收文字" in texts_to(777)[-1] and conn.execute("SELECT COUNT(*) AS n FROM telegram_replies WHERE tg_message_id = 13").fetchone()["n"] == 0,
   "non-text reply refused")
upd(msg(777, 10, "你好，欢迎！"), edited=True)
poller.once()
ok(conn.execute("SELECT text, edited_at FROM telegram_replies WHERE tg_message_id = 10").fetchone()["text"] == "你好，欢迎！", "edit follows")
upd(msg(555, 14, "冒充回复", reply_to=mid))
poller.once()
ok(conn.execute("SELECT COUNT(*) AS n FROM telegram_replies WHERE tg_message_id = 14").fetchone()["n"] == 0, "others can't reply")
upd(msg(-100, 15, "群里", reply_to=mid, type="group"))
poller.once()
ok(conn.execute("SELECT COUNT(*) AS n FROM telegram_replies WHERE tg_message_id = 15").fetchone()["n"] == 0, "group messages ignored")

# ---- 出错 ----
state["conflict"] = True
ok(poller.once() == telegram.RETRY and status()["state"] == "error" and "409" in status()["message"] and calls[-1][0] == "deleteWebhook",
   "409 -> error, webhook removed")
state["conflict"] = False
poller.once()
ok(status()["state"] == "ok", "back to ok")

# ---- 接口进程那一半 ----
# 线上两个容器各有各的句柄；测试里共用一份凭证文件，接口进程那份配成只读（往数据源库写就报错），内网接口另用可写的连接。
import psycopg, types
from psycopg.rows import dict_row
inbox.store = types.SimpleNamespace(connect=lambda: psycopg.connect(row_factory=dict_row), kv_del=store.kv_del, kv_set=store.kv_set)
inbox_srv = inbox.start(conn, port=0)
config["inbox"]["url"] = f"http://127.0.0.1:{inbox_srv.server_address[1]}"
config["chat"].update({"per_minute": 3, "per_day": 5, "site_per_day": 7})
write_config()
SECRETS.write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\nINFLUENCIAL_PREVIEW_API_TOKEN=ptok\nINFLUENCIAL_PREVIEW_ADMIN_TOKEN=padm\n"
                   + env.extra_schema("PROD_") + env.extra_schema("PREVIEW_") + env.source_readonly())
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"


def req(method, path, body=None, token="padm"):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(base + path, data=data, method=method,
                               headers={"Authorization": f"Bearer {token}", **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


ok(req("GET", "/v1/chat/ready", token="ptok") == (200, {"ready": True}), "ready through the API")
ID = {"name": "Ann", "email": "ann@example.com"}
for extra, why in (({"name": "Ann", "email": "ann@example"}, "bad email"), ({"email": "a b@x.io"}, "space in email"),
                   ({"name": "长" * 51, "email": "ann@example.com"}, "long name")):
    s, b = req("POST", "/v1/admin/chat", {"text": "你好", "ip": "6.6.6.6", **extra})
    ok(s == 400 and b["error"] == "bad_message" and b["message"], f"bad name or email refused: {why}: {b}")
ok(not store.connect_site("preview").execute("SELECT 1 FROM chat_conversations").fetchone(), "nothing kept for a bad name or email")
s, b = req("POST", "/v1/admin/chat", {"text": "  你好呀\r\n第二行  ", "page": "/photo/53712345678", "ip": "1.2.3.4", "place": "美国",
                                      "name": "  Ann \n Lee ", "email": " ann@example.com "})
tok1 = b and b.get("token")
ok(s == 200 and isinstance(tok1, str) and len(tok1) >= 40 and [(m["from"], m["text"]) for m in b["messages"]] == [("me", "你好呀\n第二行")],
   f"first message opens a conversation: {s} {b}")
ok(sent[-1]["chat_id"] == 777 and sent[-1]["text"] == "#1 · Ann Lee <ann@example.com> · 美国 · /photo/53712345678 · 预览站\n\n你好呀\n第二行",
   f"owner sees who/where: {sent[-1]['text']!r}")
tg1 = sent[-1]["message_id"]
upd(msg(777, 20, "收到", reply_to=tg1))
poller.once()
s, b = req("GET", "/v1/admin/chat?c=" + tok1)
ok(s == 200 and b["started"] is True and [(m["from"], m["text"]) for m in b["messages"]] == [("me", "你好呀\n第二行"), ("owner", "收到")],
   f"reply shows up: {b}")
# 上面几条当作是几秒前发的（同一秒里分不出先后，排序是访客的在前）。
with store.connect_site("preview") as sc:
    sc.execute("UPDATE chat_messages SET created_at = created_at - 20")
conn.execute("UPDATE telegram_replies SET created_at = created_at - 10")
conn.commit()
s, b = req("POST", "/v1/admin/chat", {"token": tok1, "text": "谢谢", "page": "//evil", "ip": "1.2.3.4", "name": "Mallory", "email": "m@x.io"})
ok(s == 200 and b["token"] is None and [m["text"] for m in b["messages"]] == ["你好呀\n第二行", "收到", "谢谢"], f"same conversation continues: {b}")
ok(sent[-1]["text"] == "#1 · Ann Lee <ann@example.com> · 预览站\n\n谢谢", f"bad page dropped, no place given, name kept: {sent[-1]['text']!r}")
ok(req("GET", "/v1/admin/chat?c=nope-nope-nope-nope-nope")[0] == 404 and req("GET", "/v1/admin/chat")[0] == 404, "unknown conversation -> 404")
ok(req("GET", "/v1/admin/chat?c=" + tok1, token="adm")[0] == 404, "the other site can't read it")
ok(req("POST", "/v1/admin/chat", {"text": "x"}, token="ptok")[0] == 401 and req("GET", "/v1/admin/chat?c=" + tok1, token="ptok")[0] == 401,
   "read token can't touch conversations")
for body, why in (({"text": "   "}, "empty"), ({"text": 5}, "not text"), ({"text": "长" * 1001}, "too long")):
    ok(req("POST", "/v1/admin/chat", {**body, **ID, "ip": "9.9.9.9"})[1]["error"] == "bad_message", f"bad message refused: {why}")

# 转不出去：整条作废，访客那边回 502，库里不留
before = store.connect_site("preview").execute("SELECT COUNT(*) AS n FROM chat_messages").fetchone()["n"]
state["fail_send"] = "Forbidden: bot was blocked by the user"
s, b = req("POST", "/v1/admin/chat", {"token": tok1, "text": "发不出去", "ip": "5.5.5.5"})
ok(s == 502 and b["error"] == "upstream" and "blocked" in b["message"], f"Telegram refused -> 502: {s} {b}")
s, b = req("POST", "/v1/admin/chat", {"text": "新对话也发不出去", "ip": "5.5.5.5", **ID})
after = store.connect_site("preview").execute("SELECT COUNT(*) AS n, (SELECT COUNT(*) FROM chat_conversations) AS c FROM chat_messages").fetchone()
ok(s == 502 and after["n"] == before and after["c"] == 1, f"nothing kept when forwarding failed: {after}")
state["fail_send"] = None

# 限频：同一个 IP 每分钟 3 条（上面 1.2.3.4 发了 2 条），整个站点每天 7 条
ok(req("POST", "/v1/admin/chat", {"token": tok1, "text": "三", "ip": "1.2.3.4"})[0] == 200, "third message in a minute ok")
s, b = req("POST", "/v1/admin/chat", {"token": tok1, "text": "四", "ip": "1.2.3.4"})
ok(s == 429 and b["error"] == "rate_limited", "fourth in a minute -> 429")
optional = ({}, {"name": "Bob"}, {"email": "c@example.org"}, {"name": "  ", "email": " "})
codes = [req("POST", "/v1/admin/chat", {"text": f"别人{i}", "ip": f"7.7.7.{i}", **(optional[i] if i < len(optional) else ID)})[0] for i in range(6)]
ok(codes == [200, 200, 200, 200, 429, 429], f"name and email optional; site-wide daily cap: {codes}")
heads = [t.split("\n", 1)[0] for t in texts_to(777)[-4:]]
ok([h.split(" · ")[1:2] for h in heads] == [["预览站"], ["Bob"], ["<c@example.org>"], ["预览站"]], f"owner sees whatever was given: {heads}")

# 没绑定（或机器人停了）：不能用
config["chat"]["site_per_day"] = 100
write_config()
store.kv_del(conn, "telegram:owner")
s, b = req("POST", "/v1/admin/chat", {"token": tok1, "text": "没绑定", "ip": "8.8.8.8"})
ok(s == 503 and b["error"] == "chat_not_ready", f"unbound -> 503: {s} {b}")
poller.once()
ok(status()["state"] == "need_login" and req("GET", "/v1/chat/ready", token="ptok")[1] == {"ready": False}, "unbound -> not ready")

# 要邮件回复的消息：还是对话里的一条，Email 必填；所有者的回复进对话框，同时发邮件
import mail
mails, boom = [], []


def fake_send_reply(info, text):
    if boom:
        raise mail.SendError("Mailgun 说钥匙不对")
    mails.append((info, text))


mail.send_reply = fake_send_reply
config["chat"].update({"per_minute": 100, "per_day": 100})
write_config()
p5 = telegram.pair(conn)
upd(msg(777, 40, f"/start {p5['code']}", name="Bo"))
poller.once()
# 发之前要验证邮箱：发验证链接、点开、以后不分大小写都不用再验证
verifications = []


def fake_send_plain(to, subject, text):
    if boom:
        raise mail.SendError("Mailgun 说钥匙不对")
    verifications.append((to, subject, text))


mail.send_plain = fake_send_plain


def verify_req(email, send=False, ip="4.4.4.4"):
    return req("POST", "/v1/admin/mail-verify", {"email": email, "send": send, "ip": ip, "subject": "验证", "text": "点这里 {link}",
                                                 "done": "验证成功 <回去吧>"})


def click(path, method="GET", host=None):
    r = urllib.request.Request(base + path, method=method, headers={"Host": host} if host else {})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


s, b = req("POST", "/v1/admin/chat", {"mail": True, "text": "约稿", "ip": "3.3.3.3", "email": "Carol@Example.com"})
ok(s == 403 and b["error"] == "unverified", f"unverified address can't send: {s} {b}")
ok(verify_req("Carol@Example.com") == (200, {"verified": False}) and not verifications, "checking sends nothing")
boom.append(1)
ok(verify_req("Carol@Example.com", True)[0] == 502, "verification mail not sent -> 502")
boom.clear()
ok(verify_req("Carol@Example.com", True) == (200, {"verified": False, "sent": True}), "verification mail sent")
to, subject, text = verifications[-1]
link = text.split()[-1]
ok(to == "Carol@Example.com" and subject == "验证" and link.startswith("https://verify.example.org/") and len(link.rsplit("/", 1)[1]) == 43,
   f"link: {link}")
path = "/" + link.rsplit("/", 1)[1]
ok(click(path, "HEAD")[0] == 404 and verify_req("carol@example.com")[1] == {"verified": False}, "HEAD doesn't verify")
ok(click("/" + "x" * 43)[0] == 404 and verify_req("carol@example.com")[1] == {"verified": False}, "unknown link")
ok(click("/v1/admin/chat", host="verify.example.org")[0] == 404, "nothing else on the verify host")
s, page = click(path, host="verify.example.org")
ok(s == 200 and "验证成功 &lt;回去吧&gt;" in page and click(path)[0] == 200, f"clicked: {s}")
ok(verify_req("CAROL@example.COM", True) == (200, {"verified": True}) and len(verifications) == 1, "verified once, any case, no second mail")
ok(req("POST", "/v1/admin/mail-verify", {"email": "carol@example.com"}, token="adm")[1] == {"verified": False}, "each site has its own list")
ok([verify_req("eve@example.com", True, f"2.2.2.{i}")[0] for i in range(4)] == [200, 200, 200, 429], "per-address limit")
ok([verify_req(f"e{i}@example.com", True, "2.2.9.9")[0] for i in range(6)] == [200] * 5 + [429], "per-IP limit")
with store.connect_site("preview") as sc:
    sc.execute("INSERT INTO mail_verifications (token_hash, email, done, created_at, verified_at) VALUES ('h', 'dan@example.com', '', 1, 1)")

for extra, why in (({}, "no email"), ({"email": "d@example"}, "bad email"), ({"email": "a<b>@x.io"}, "address replies can't use")):
    s, b = req("POST", "/v1/admin/chat", {"mail": True, "text": "约稿", "ip": "3.3.3.3", **extra})
    ok(s == 400 and b["error"] == "bad_message", f"mail refused: {why}: {b}")
s, b = req("POST", "/v1/admin/chat", {"mail": True, "text": "约稿", "ip": "3.3.3.3", "email": "carol@example.com"})
tok3 = b.get("token")
asked = sent[-1]["message_id"]
ok(s == 200 and tok3 and [m["text"] for m in b["messages"]] == ["约稿"]
   and sent[-1]["text"].endswith("<carol@example.com> · 预览站\n✉️ 回复会同时发邮件给对方\n\n约稿"), f"mail is an ordinary message: {sent[-1]['text']!r}")
upd(msg(777, 41, "可以", reply_to=asked))
poller.once()
ok(mails == [({"to": "carol@example.com", "subject": "EXAMPLE.ORG", "message_id": "", "references": ""}, "可以")]
   and reactions[-1]["message_id"] == 41, f"reply is mailed: {mails}")
ok([m["text"] for m in req("GET", "/v1/admin/chat?c=" + tok3)[1]["messages"]][-1] == "可以", "and shows in the window")
upd(msg(777, 42, "再补一句", reply_to=41))
poller.once()
ok(mails[-1][1] == "再补一句", "following up on own reply is mailed too")
upd(msg(777, 42, "改了"), edited=True)
poller.once()
ok(len(mails) == 2, "edits aren't mailed again")
req("POST", "/v1/admin/chat", {"token": tok3, "text": "在线聊", "ip": "3.3.3.3"})
upd(msg(777, 43, "好", reply_to=sent[-1]["message_id"]))
poller.once()
ok(len(mails) == 2 and reactions[-1]["message_id"] == 43, "an ordinary message gets no mail")
s, b = req("POST", "/v1/admin/chat", {"token": tok3, "mail": True, "text": "换个邮箱", "ip": "3.3.3.3", "email": "dan@example.com"})
boom.append(1)
upd(msg(777, 44, "收到", reply_to=sent[-1]["message_id"]))
poller.once()
ok(s == 200 and b["token"] is None and "邮件没发出去" in texts_to(777)[-1] and reactions[-1]["message_id"] == 43,
   f"same conversation; failed mail reported, no mark: {texts_to(777)[-1]!r}")
boom.clear()
upd(msg(777, 45, "重发", reply_to=sent[-2]["message_id"]))
poller.once()
ok(mails[-1][0]["to"] == "dan@example.com", f"goes to the address given with that message: {mails[-1][0]['to']}")
store.kv_del(conn, "telegram:owner")
poller.once()

# 仪表盘
s, b = req("GET", "/v1/status", token="ptok")
ok(s == 200 and b["chat"] == {"bot": "test_bot", "bound": False, "owner": None, "ready": False, "conversations": 6, "last_24h": 10},
   f"status: {b and b['chat']}")
s, b = req("GET", "/v1/status", token="tok")
ok(s == 200 and b["chat"]["conversations"] == 0, "the other site has its own conversations")

# 令牌不对
creds.set_value("telegram-token", "4242:wrong")
ok(poller.once() == 300 and status()["state"] == "auth_invalid", "bad token -> auth_invalid")
ok(all(TOKEN not in json.dumps(v) for v in store.job_statuses(conn).values()), "token never in statuses")

srv.shutdown()
inbox_srv.shutdown()
fake.shutdown()
conn.close()
env.finish()
