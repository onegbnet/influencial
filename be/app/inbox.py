"""抓取进程的内网接口：后台填凭据、扫码登录时，接口进程（api.py）经它转话给抓取进程，凭据只落在抓取进程这边。

只在 boxnet 上用（接口容器按 config.json 的 inbox.url 找过来，默认 http://crawler:8081）。暗号每次启动随机生成，
写进数据源库的 kv（inbox_token），接口进程用只读角色读到它；进程一重启旧暗号就作废。
- GET  /creds                 每样凭据现在用的是哪来的、什么时候设的、到期和续期时间（不含值）
- PUT  /creds/<编号>           后台粘贴的值（{"value": …}），存好后用它的任务下一轮就跑，不等重试时间
- POST /login/bilibili         要一个 B站登录二维码
- GET  /login/bilibili/<id>    问一次扫码的进展
- POST /telegram/pair          对话框的机器人要一个一次性的绑定暗号，回在 Telegram 里打开机器人的地址（telegram.py）
- POST /chat/send              把访客的一条消息（{"thread": "站点:对话的随机号", "text": …, "mail_to": 回复要发到的邮箱或空}）
                               转给所有者，回它在 Telegram 上的号
- POST /mail/verify            发一封邮箱验证信（{"to", "subject", "text"}），经 Mailgun 以 hi@ 发（verify.py）
- POST /mail/send?from=<信封发件人>  请求体是一封发到 hi@ 的原始邮件（message/rfc822），拆开转给所有者（telegram.send_mail，mail.py），
                               回发了几条；拆不出来、验证不过回 422
值只进不出：这里没有任何接口会把凭据的值回给调用的一方，日志里也只记编号。
"""

import hmac
import json
import secrets
import threading
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import bilibili_login
import creds
import mail
import store
import telegram
from common import cfg, log

PORT = 8081
TOKEN_KEY = "inbox_token"
MAX_BODY = 16 << 10
_token = ""
THREAD = re.compile(r"^(prod|preview):[0-9a-f]{24}$")


def wake(conn, jobs) -> None:
    """让这些任务下一轮（30 秒内）就跑：清掉重试时间和上次跑的时间。"""
    for job in jobs:
        store.kv_del(conn, f"retry_at:{job}")
        store.kv_del(conn, f"last_run:{job}")


class Handler(BaseHTTPRequestHandler):
    server_version = "influencial-inbox"
    sys_version = ""
    timeout = 30

    def do_GET(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        try:
            if not _token or not hmac.compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {_token}".encode()):
                return self._send(401, {"error": "unauthorized"})
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            cmd = self.command
            if cmd == "GET" and parts == ["creds"]:
                return self._send(200, creds.info())
            if cmd == "PUT" and len(parts) == 2 and parts[0] == "creds":
                body = self._body()
                try:
                    jobs = creds.set_value(parts[1], body.get("value"))
                except creds.BadValue as e:
                    return self._send(400, {"error": "bad_value", "message": str(e)})
                with store.connect() as conn:
                    wake(conn, jobs)
                log(f"inbox: 后台换了凭据 {parts[1]}，{'、'.join(jobs)} 下一轮就跑")
                return self._send(200, {"ok": True, "jobs": list(jobs)})
            if cmd == "POST" and parts == ["login", "bilibili"]:
                return self._send(200, bilibili_login.qr_start())
            if cmd == "GET" and len(parts) == 3 and parts[:2] == ["login", "bilibili"]:
                with store.connect() as conn:
                    r = bilibili_login.qr_poll(parts[2], conn)
                    if r["state"] == "done":
                        wake(conn, creds.SESSIONS["bilibili"][3])
                return self._send(200, r)
            if cmd == "POST" and parts == ["telegram", "pair"]:
                with store.connect() as conn:
                    return self._send(200, telegram.pair(conn))
            if cmd == "POST" and parts == ["chat", "send"]:
                body = self._body()
                thread, text, mail_to = body.get("thread"), body.get("text"), body.get("mail_to") or ""
                if (not isinstance(thread, str) or not THREAD.match(thread) or not isinstance(text, str) or not text.strip()
                        or not isinstance(mail_to, str) or (mail_to and not mail.ADDR_RE.match(mail_to))):
                    return self._send(400, {"error": "bad_message"})
                with store.connect() as conn:
                    return self._send(200, {"message_id": telegram.send(conn, thread, text, mail_to)})
            if cmd == "POST" and parts == ["mail", "verify"]:
                body = self._body()
                to, subject, text = (body.get(k) for k in ("to", "subject", "text"))
                if not all(isinstance(x, str) and x for x in (to, subject, text)) or not mail.ADDR_RE.match(to):
                    return self._send(400, {"error": "bad_message"})
                try:
                    mail.send_plain(to, subject, text)
                except mail.SendError as e:
                    log(f"inbox: 验证信没发出去：{e}")
                    return self._send(502, {"error": "upstream", "message": str(e)})
                log("inbox: 发了一封邮箱验证信")
                return self._send(200, {"ok": True})
            if cmd == "POST" and parts == ["mail", "send"]:
                raw = self._raw(int(cfg("mail", "max_bytes")))
                sender = (parse_qs(urlparse(self.path).query).get("from") or [""])[0][:300]
                try:
                    with store.connect() as conn:
                        n = telegram.send_mail(conn, raw, sender)
                except mail.Refused as e:
                    log(f"inbox: 一封发到 hi@ 的信没转：{e}")
                    return self._send(422, {"error": "refused", "message": str(e)})
                log(f"inbox: 转了一封发到 hi@ 的信（{n} 条）")
                return self._send(200, {"messages": n})
            return self._send(404, {"error": "not_found"})
        except creds.BadValue as e:
            self._send(400, {"error": "bad_value", "message": str(e)})
        except telegram.NotReady as e:
            self._send(503, {"error": "chat_not_ready", "message": str(e)})
        except telegram.ApiRefused as e:
            msg = "Telegram 说令牌不对：在 @BotFather 里看一下，重新填" if e.code == 401 else f"Telegram 拒绝了：{e.code} {e.description}"[:300]
            self._send(502, {"error": "upstream", "message": msg})
        except (bilibili_login.FetchError, telegram.FetchError) as e:
            self._send(502, {"error": "upstream", "message": str(e)})
        except Exception as e:
            # 只记异常的类型，不记内容：内容里可能带着请求体。
            log(f"inbox: {self.command} {urlparse(self.path).path} 出错 {type(e).__name__}")
            self._send(500, {"error": "internal"})

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 < n <= MAX_BODY:
            raise creds.BadValue("请求体太大或是空的")
        try:
            d = json.loads(self.rfile.read(n))
        except ValueError:
            raise creds.BadValue("请求体不是 JSON")
        if not isinstance(d, dict):
            raise creds.BadValue("请求体要是 JSON 对象")
        return d

    def _raw(self, limit: int) -> bytes:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 < n <= limit:
            raise creds.BadValue("请求体太大或是空的")
        return self.rfile.read(n)

    def _send(self, code: int, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


def start(conn, port: int | None = None) -> ThreadingHTTPServer:
    """换一个新暗号写进 kv，再开内网接口。"""
    global _token
    _token = secrets.token_urlsafe(32)
    store.kv_set(conn, TOKEN_KEY, _token)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT if port is None else port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, name="inbox", daemon=True).start()
    log(f"inbox: 内网接口在 {srv.server_address[1]} 端口")
    return srv
