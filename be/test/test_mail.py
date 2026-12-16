"""测 hi@ 的邮件：拆信（mail.py：正文、只有网页格式的、附件、嵌在正文里的图、Reply-To、验证结果只认最上面那一行 Cloudflare 的）、
转到 Telegram（telegram.send_mail：分条、每条都带回信信息、附件作为文件）、所有者回复以 hi@ 经 Mailgun 回信（telegram.handle：
主题加 Re:、接在原信的串里、不是机器人发的那条不认、没钥匙和钥匙不对的说明），再经真的接口进程（/v1/mail/inbound）和内网接口（/mail/send）
走一遍：令牌、拒收（422）、太大。用本机起的假 Telegram 和假 Mailgun，不联网（数据库用 PG 测试库）。用法：python3 be/test/test_mail.py"""

import base64, email.header, email.utils, json, os, re, sys, threading, urllib.error, urllib.parse, urllib.request
from email.message import EmailMessage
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
import api, creds, inbox, mail, store, telegram

TOKEN = "4242:test-token"
OWNER = 777
BOT = 42
state = {"next_id": 100, "updates": [], "mailgun": 200}
sent, docs, reactions, mailgun = [], [], [], []


class FakeTelegram(BaseHTTPRequestHandler):
    def do_POST(self):
        tok, _, method = self.path.lstrip("/").partition("/")
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if tok != f"bot{TOKEN}":
            return self._json(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
        if method == "sendDocument":
            ctype = self.headers.get("Content-Type", "")
            boundary = ctype.split("boundary=", 1)[1].encode()
            fields = {}
            for chunk in raw.split(b"--" + boundary)[1:-1]:
                head, _, data = chunk[2:].partition(b"\r\n\r\n")
                head = head.decode()
                name = re.search(r'name="([^"]*)"', head).group(1)
                fn = re.search(r'filename="([^"]*)"', head)
                fields[name] = (fn.group(1) if fn else None, data[:-2])
            docs.append({"chat_id": int(fields["chat_id"][1]), "caption": fields["caption"][1].decode(),
                         "filename": fields["document"][0], "data": fields["document"][1]})
            state["next_id"] += 1
            return self._json(200, {"ok": True, "result": {"message_id": state["next_id"]}})
        body = json.loads(raw or b"{}")
        if method == "getMe":
            return self._json(200, {"ok": True, "result": {"id": BOT, "is_bot": True, "username": "test_bot"}})
        if method == "getUpdates":
            got = [u for u in state["updates"] if u["update_id"] >= body.get("offset", 0)]
            state["updates"] = got
            return self._json(200, {"ok": True, "result": got})
        if method == "sendMessage":
            state["next_id"] += 1
            sent.append({**body, "message_id": state["next_id"]})
            return self._json(200, {"ok": True, "result": {"message_id": state["next_id"]}})
        if method == "setMessageReaction":
            reactions.append(body)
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


class FakeMailgun(FakeTelegram):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        mailgun.append({"path": self.path, "auth": self.headers.get("Authorization", ""),
                        "form": urllib.parse.parse_qs(raw.decode(), keep_blank_values=True)})
        if state["mailgun"] == 401:
            return self._json(401, {"message": "Invalid private key"})
        return self._json(200, {"id": "<x@example.org>", "message": "Queued. Thank you."})


tg = ThreadingHTTPServer(("127.0.0.1", 0), FakeTelegram)
mg = ThreadingHTTPServer(("127.0.0.1", 0), FakeMailgun)
for s in (tg, mg):
    threading.Thread(target=s.serve_forever, daemon=True).start()
telegram.API = f"http://127.0.0.1:{tg.server_address[1]}/"
config["mail"]["mailgun_api"] = f"http://127.0.0.1:{mg.server_address[1]}/v3"
write_config()

conn = store.connect(init=True)
(env.data / "secrets").mkdir(exist_ok=True)
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.write_text("")
creds.set_value("telegram-token", TOKEN)
store.kv_set(conn, "telegram:bot", json.dumps({"id": BOT, "username": "test_bot"}))
store.kv_set(conn, "telegram:owner", json.dumps({"chat_id": OWNER, "name": "Gao", "bot_id": BOT, "at": common.now()}))
conn.commit()

CF = "mx.cloudflare.net; spf=pass smtp.mailfrom=example.com; dkim=pass header.d=example.com; dmarc=pass header.from=example.com"


def letter(body="你好，站长。\n\n第二段。", subject="请教一个问题", frm="张三 <zhang@example.com>", auth=(CF,), html=None,
           attach=None, inline=False, reply_to=None, refs="<a@example.com> <b@example.com>") -> bytes:
    m = EmailMessage()
    for a in auth:
        m["Authentication-Results"] = a
    m["From"] = frm
    m["To"] = "hi@example.org"
    m["Subject"] = subject
    m["Message-ID"] = "<orig-1@example.com>"
    if refs:
        m["References"] = refs
    if reply_to:
        m["Reply-To"] = reply_to
    if html is not None:
        m.set_content(html, subtype="html")
    else:
        m.set_content(body)
    if inline:
        m.add_related(b"\x89PNG-logo", maintype="image", subtype="png", cid="<logo@x>")
    if attach:
        m.add_attachment(attach[1], maintype="application", subtype="pdf", filename=attach[0])
    return m.as_bytes()


def link_of(text: str) -> str:
    return re.search(r'<a href="([^"]+)">', text).group(1).replace("&amp;", "&")


# ---- 拆信 ----
m = mail.parse(letter(attach=("报价单.pdf", b"%PDF-1.4 x" * 100), inline=True))
ok(m["name"] == "张三" and m["from"] == "zhang@example.com" and m["reply_to"] == "zhang@example.com", f"sender: {m['name']} {m['from']}")
ok(m["subject"] == "请教一个问题" and m["message_id"] == "<orig-1@example.com>" and m["references"] == "<a@example.com> <b@example.com>",
   "subject, Message-ID, References")
ok(m["text"] == "你好，站长。\n\n第二段。", f"plain text body: {m['text']!r}")
ok([a["name"] for a in m["attachments"]] == ["报价单.pdf"] and m["attachments"][0]["data"] == b"%PDF-1.4 x" * 100 and m["inline_images"] == 1,
   "attachment kept, inline image only counted")
ok(m["auth"] == {"spf": "pass", "dkim": "pass", "dmarc": "pass"}, f"Cloudflare's auth results: {m['auth']}")
m = mail.parse(letter(auth=("evil.example; dmarc=pass", CF)))
ok(m["auth"] is None, "only the topmost Authentication-Results counts, and only Cloudflare's")
m = mail.parse(letter(auth=()))
ok(m["auth"] is None, "no Authentication-Results -> unknown")
try:
    mail.parse(letter(auth=("mx.cloudflare.net; spf=pass; dkim=none; dmarc=fail",)))
    ok(False, "DMARC fail refused")
except mail.Refused:
    ok(True, "DMARC fail refused")
config["mail"]["reject_dmarc_fail"] = False
write_config()
ok(mail.parse(letter(auth=("mx.cloudflare.net; spf=pass; dkim=none; dmarc=fail",)))["auth"]["dmarc"] == "fail", "DMARC fail let through when the setting is off")
config["mail"]["reject_dmarc_fail"] = True
write_config()
m = mail.parse(letter(html="<html><head><style>p{}</style></head><body><p>第一段<b>加粗</b></p><div>第二段</div><script>x()</script></body></html>"))
ok(m["text"] == "第一段加粗\n\n第二段", f"html-only mail turned into text: {m['text']!r}")
m = mail.parse(letter(reply_to="助理 <assist@example.com>"))
ok(m["reply_to"] == "assist@example.com" and m["from"] == "zhang@example.com", "Reply-To is where the reply goes")
ok(mail.parse(letter(frm="not an address"), "bounce@example.org")["from"] == "bounce@example.org", "falls back to the envelope sender")
SPLIT_NAME = "站长（Site Owner，示例的世界/EXAMPLE.ORG）"
split = re.sub(rb"(?m)^From: .*$", ("From: " + mail.from_header(SPLIT_NAME, "hi@example.org").replace(" <", "\n <", 1)).encode(), letter(), count=1)
m = mail.parse(split, "bounce@example.org")
ok(m["name"] == SPLIT_NAME and m["from"] == "hi@example.org", f"name split into several encoded words, no stray spaces: {m['name']!r}")
try:
    mail.parse(letter(frm="not an address"))
    ok(False, "no usable sender refused")
except mail.Refused:
    ok(True, "no usable sender refused")

# ---- 发给所有者的几条 ----
m = mail.parse(letter(attach=("a.pdf", b"x" * 3000)))
parts = mail.telegram_parts(m, 5)
ok(len(parts) == 1 and parts[0].startswith('<a href="https://example.org/#mail=') and "✉️ 邮件</a> · 张三 &lt;zhang@example.com&gt;" in parts[0]
   and "主题：请教一个问题" in parts[0] and "附件：a.pdf（3 KB）" in parts[0] and parts[0].endswith("你好，站长。\n\n第二段。"), "first message laid out")
info = mail.reply_info({"entities": [{"type": "text_link", "offset": 0, "length": 5, "url": link_of(parts[0])}]})
ok(info == {"to": "zhang@example.com", "subject": "请教一个问题", "message_id": "<orig-1@example.com>",
            "references": "<a@example.com> <b@example.com>"}, f"reply info round trip: {info}")
ok(mail.reply_info({"entities": [{"type": "text_link", "url": "https://example.com/"}]}) is None
   and mail.reply_info({"entities": [{"type": "text_link", "url": mail.link_prefix() + "!!"}]}) is None, "other links and garbage ignored")
long = "\n".join(f"第 {i} 行：" + "字" * 60 for i in range(400))
parts = mail.telegram_parts(mail.parse(letter(body=long)), 5)
units = [len(re.sub(r"<[^>]+>", "", p).encode("utf-16-le")) // 2 for p in parts]
ok(len(parts) == 5 and max(units) <= 4096 and all(p.startswith('<a href="https://example.org/#mail=') for p in parts)
   and "✉️ 邮件（续 2/5）" in parts[1] and "后面还有约" in parts[-1], f"long mail split and capped: {units}")
one_line = mail.telegram_parts(mail.parse(letter(body="长" * 9000)), 5)
ok(len(one_line) == 3 and sum(p.count("长") for p in one_line) == 9000, "a single very long line is cut by length")
ok("没拿到发件域的验证结果" in mail.telegram_parts(mail.parse(letter(auth=())), 5)[0], "unknown auth flagged")
ok("没有通过 DMARC 验证" in mail.telegram_parts(mail.parse(letter(auth=("mx.cloudflare.net; spf=pass; dkim=pass; dmarc=none",))), 5)[0],
   "no DMARC verdict flagged")
ok("&lt;b&gt;" in mail.telegram_parts(mail.parse(letter(body="<b>不是标签</b>")), 5)[0], "body is escaped")

# ---- 回信的字段 ----
f = dict(mail.reply_fields(info, "谢谢，回你。"))
ok(f["to"] == "zhang@example.com" and f["subject"] == "Re: 请教一个问题" and f["text"] == "谢谢，回你。"
   and f["h:In-Reply-To"] == "<orig-1@example.com>" and f["h:References"] == "<a@example.com> <b@example.com> <orig-1@example.com>", f"reply fields: {f}")
ok(email.utils.parseaddr(f["from"])[1] == "hi@example.org", f"from hi@: {f['from']}")
LONG_NAME = "站长（Site Owner，示例的世界/EXAMPLE.ORG）"
frm = mail.from_header(LONG_NAME, "hi@example.org")
words = frm.rsplit(" <", 1)[0].split()
ok(len(words) > 1 and all(len(w) <= 75 for w in words) and str(email.header.make_header(email.header.decode_header(frm.rsplit(" <", 1)[0]))) == LONG_NAME
   and frm.endswith(" <hi@example.org>"), f"long display name -> several encoded words, each <= 75: {frm}")
ok(mail.from_header("EXAMPLE.ORG", "hi@example.org") == '"EXAMPLE.ORG" <hi@example.org>', "ASCII display name not encoded")
ok(dict(mail.reply_fields({**info, "subject": "RE: 已经回过"}, "x"))["subject"] == "RE: 已经回过", "no double Re:")
ok("h:In-Reply-To" not in dict(mail.reply_fields({**info, "message_id": ""}, "x")), "no Message-ID -> no threading headers")

# ---- 经机器人转给所有者 ----
n = telegram.send_mail(conn, letter(attach=("报价单.pdf", b"%PDF data")))
ok(n == 2 and len(sent) == 1 and sent[0]["chat_id"] == OWNER and sent[0]["parse_mode"] == "HTML" and len(docs) == 1
   and docs[0]["filename"] == "报价单.pdf" and docs[0]["data"] == b"%PDF data" and "📎 附件</a> · 报价单.pdf" in docs[0]["caption"],
   f"text and attachment sent: {n} {docs and docs[0]['caption']}")
ok(mail.reply_info({"caption_entities": [{"type": "text_link", "url": link_of(docs[0]["caption"])}]})["to"] == "zhang@example.com",
   "the attachment message carries the reply info too")
config["mail"]["max_attachment_bytes"] = 5
write_config()
docs.clear()
telegram.send_mail(conn, letter(attach=("big.pdf", b"0123456789")))
ok(not docs, "attachment over the limit not uploaded (only listed)")
config["mail"]["max_attachment_bytes"] = 20 << 20
write_config()

# ---- 所有者回复 ----
MAIL_LINK = link_of(sent[0]["text"])
poller = telegram.Poller()
uid = [5000]


def reply(text, to_text=None, url=None, from_id=BOT, photo=False):
    uid[0] += 1
    to = {"message_id": 101, "from": {"id": from_id, "is_bot": from_id == BOT}, "chat": {"id": OWNER, "type": "private"},
          "text": to_text or "✉️ 邮件 · 张三", "entities": [{"type": "text_link", "offset": 0, "length": 5, "url": url or MAIL_LINK}]}
    m = {"message_id": uid[0], "date": common.now(), "chat": {"id": OWNER, "type": "private"}, "from": {"id": OWNER}, "reply_to_message": to}
    if photo:
        m["photo"] = [{"file_id": "x"}]
    else:
        m["text"] = text
    state["updates"].append({"update_id": uid[0], "message": m})
    poller.once()


sent.clear()
reply("收到，谢谢。")
ok(sent and "还没填 Mailgun 的钥匙" in sent[-1]["text"] and not mailgun, "no Mailgun key -> told, nothing sent")
creds.set_value("mailgun-key", "key-test")
reply("收到，谢谢。")
ok(len(mailgun) == 1 and reactions and reactions[-1]["reaction"][0]["emoji"] == "👌", f"reply mailed and marked: {reactions[-1:]}")
g = mailgun[0]
ok(g["path"] == "/v3/example.org/messages" and g["auth"] == "Basic " + base64.b64encode(b"api:key-test").decode()
   and g["form"]["to"] == ["zhang@example.com"] and g["form"]["subject"] == ["Re: 请教一个问题"] and g["form"]["text"] == ["收到，谢谢。"]
   and g["form"]["h:In-Reply-To"] == ["<orig-1@example.com>"], f"Mailgun got it: {g['path']} {g['form'].get('subject')}")
reply("x", from_id=OWNER)
ok(len(mailgun) == 1 and telegram.HINT in sent[-1]["text"], "a link in the owner's own message is not trusted")
reply(None, photo=True)
ok(len(mailgun) == 1 and "只能写文字" in sent[-1]["text"], "photo reply refused")
state["mailgun"] = 401
reply("再回一次")
ok(len(mailgun) == 2 and "钥匙不对" in sent[-1]["text"], "bad Mailgun key -> told")
state["mailgun"] = 200
ok("key-test" not in json.dumps(sent, ensure_ascii=False), "key never shown in Telegram")
# 后台 API keys 那一页整行复制：前面带着 Key ID 和一个空格，只用后面的钥匙
REAL_KEY = "0123456789abcdef0123456789abcdef-01234567-89abcdef"
creds.set_value("mailgun-key", "0a1b2c3d-4e5f6a7b " + REAL_KEY)
reply("带 Key ID 粘的")
ok(len(mailgun) == 3 and mailgun[-1]["auth"] == "Basic " + base64.b64encode(f"api:{REAL_KEY}".encode()).decode(),
   "Key ID pasted along with the key -> only the key is used")
ok(mail.mailgun_key("key-0123456789abcdef0123456789abcdef") == "key-0123456789abcdef0123456789abcdef"
   and mail.mailgun_key("something-else") == "something-else", "old-style key kept; unknown format used as is")

# ---- 经接口进程和内网接口走一遍 ----
import psycopg, types
from psycopg.rows import dict_row
inbox.store = types.SimpleNamespace(connect=lambda: psycopg.connect(row_factory=dict_row), kv_del=store.kv_del, kv_set=store.kv_set)
inbox_srv = inbox.start(conn, port=0)
config["inbox"]["url"] = f"http://127.0.0.1:{inbox_srv.server_address[1]}"
write_config()
SECRETS.write_text(env.source_readonly())
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"


def post(raw: bytes, token="mailtok", sender="zhang@example.com"):
    r = urllib.request.Request(f"{base}/v1/mail/inbound?from={urllib.parse.quote(sender)}", data=raw, method="POST",
                               headers={"Authorization": f"Bearer {token}", "Content-Type": "message/rfc822"})
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


ok(post(letter())[0] == 503, "no mail token configured -> 503 (sender retries later)")
SECRETS.write_text(env.source_readonly() + "INFLUENCIAL_MAIL_TOKEN=mailtok\n")
ok(post(letter(), token="wrong")[0] == 401, "wrong token -> 401")
sent.clear()
s, b = post(letter())
ok(s == 200 and b == {"ok": True, "messages": 1} and len(sent) == 1 and "请教一个问题" in sent[0]["text"], f"mail through the API: {s} {b}")
s, b = post(letter(auth=("mx.cloudflare.net; spf=pass; dkim=none; dmarc=fail",)))
ok(s == 422 and b["error"] == "refused" and len(sent) == 1, f"DMARC fail -> 422: {s} {b}")
config["mail"]["max_bytes"] = 100
write_config()
s, b = post(letter())
ok(s == 422 and len(sent) == 1, f"too big -> 422 (no point retrying): {s} {b}")
config["mail"]["max_bytes"] = 27262976
write_config()
store.kv_del(conn, "telegram:owner")
conn.commit()
s, b = post(letter())
ok(s == 503 and len(sent) == 1, f"bot not bound -> 503, sender retries later: {s} {b}")

srv.shutdown()
inbox_srv.shutdown()
tg.shutdown()
mg.shutdown()
# 机器人的连接读过就开着事务，不关的话删临时 schema 会一直等它的锁。
poller.conn.close()
conn.close()
env.finish()
