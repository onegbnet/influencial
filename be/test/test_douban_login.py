"""用假的豆瓣首页测 douban_login.run（豆瓣网页登录的保活）：没换发不动、换发了存下、删 cookie 的不跟、到期推算和提醒、
没登录、被转去验证、连不上；和粘贴 dbcl2 时引号的处理。不联网（数据库用 PG 测试库）。用法：python3 be/test/test_douban_login.py"""

import json, os, sys, urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
json.dump(json.load(open(APP / "config.example.json")), open(common.CONFIG_FILE, "w"))
import creds, store, douban_login

conn = store.connect(init=True)
os.makedirs(env.data / "secrets", exist_ok=True)
(env.data / "secrets" / "influencial.env").write_text("")
def status(): return store.job_statuses(conn)[douban_login.JOB]

LOGGED_IN = b'<div class="top-nav-info"><li class="nav-user-account">...</li></div>'
F = {"page": (200, "", LOGGED_IN), "set": {}, "calls": [], "down": False}
def fake_open(cookies):
    if F["down"]:
        raise douban_login.FetchError("连不上（假的）")
    F["calls"].append(dict(cookies))
    st, loc, body = F["page"]
    return st, loc, body, F["set"]
real_open = douban_login._open
douban_login._open = fake_open

ok(douban_login.run(conn) is None and status()["state"] == "no_secret" and not F["calls"], "no cookie -> no_secret, no request")

# 粘贴：去掉的引号再加回去，跟豆瓣发的一样；带不带引号粘都一样
creds.set_value("douban-cookie", ' "1234:OLDsecret" ')
ok(creds.cookies("douban") == {"dbcl2": '"1234:OLDsecret"'}, f"pasted dbcl2 keeps douban's quotes: {creds.cookies('douban')}")
creds.set_value("douban-cookie", "1234:OLDsecret")
ok(creds.cookies("douban") == {"dbcl2": '"1234:OLDsecret"'}, "pasted without quotes -> quoted")
ok(creds.info()["douban-cookie"]["source"] == "admin" and creds.info()["douban-cookie"]["via"] == "paste", f"info: {creds.info()['douban-cookie']}")
set_at = creds.session("douban")["set_at"]

# 没换发、没记过到期：从粘贴的时候推算一个月，记下来
ok(douban_login.run(conn) is None and status()["state"] == "ok" and "没换发" in status()["message"] and "推算" in status()["message"],
   f"no new dbcl2 -> ok: {status()}")
s = creds.session("douban")
ok(s["expires_at"] == set_at + douban_login.LIFETIME and s["expires_estimated"] is True and s["via"] == "paste",
   f"expiry estimated from paste time: {s}")
ok(F["calls"][0] == {"dbcl2": '"1234:OLDsecret"'}, "sent the stored cookie")
saved_at = s["saved_at"]
ok(douban_login.run(conn) is None and creds.session("douban")["saved_at"] == saved_at, "nothing changed -> store untouched")

# 记过明确的到期：没换发就沿用
creds.put_session("douban", {**creds.session("douban"), "expires_at": common.now() + 20 * 86400, "expires_estimated": False})
ok(douban_login.run(conn) is None and status()["state"] == "ok" and "推算" not in status()["message"], f"known expiry kept: {status()}")

# 换发了：dbcl2 换上、到期记下，另外的 cookie 一起存；删 cookie 的（空值、空引号、已过期）不跟
F["set"] = {"dbcl2": ('"1234:NEWsecret"', 1800000000), "bid": ("B1", 1830000000), "ck": ("", None), "ll": ('""', None), "push": ("x", 1000)}
F["calls"].clear()
ok(douban_login.run(conn) is None and status()["state"] == "ok" and "换发了新的 dbcl2" in status()["message"] and "bid" in status()["message"],
   f"new dbcl2 -> ok: {status()}")
s = creds.session("douban")
ok(s["cookies"] == {"dbcl2": '"1234:NEWsecret"', "bid": "B1"} and s["via"] == "refresh" and s["expires_at"] == 1800000000
   and s["expires_estimated"] is False and s.get("refreshed_at") and s["set_at"] == set_at,
   f"renewed cookie saved, deletions ignored, login time kept: {s['cookies'].keys()}")
ok("NEWsecret" not in status()["message"] and "B1" not in status()["message"], "status has names, not values")
F["set"] = {}

# 离到期不到 7 天还没换发：提醒重新填
creds.put_session("douban", {**creds.session("douban"), "expires_at": common.now() + 3 * 86400, "expires_estimated": False})
ok(douban_login.run(conn) is None and status()["state"] == "need_login" and "快到期" in status()["message"], f"near expiry -> need_login: {status()}")

# 没登录了：auth_invalid，豆瓣要删 dbcl2 也不跟着删（留着给所有者对照）
F["page"] = (200, "", "<html>登录/注册</html>".encode())
F["set"] = {"dbcl2": ("", 0)}
ok(douban_login.run(conn) is None and status()["state"] == "auth_invalid" and "后台" in status()["message"], f"logged out -> auth_invalid: {status()}")
ok(creds.cookies("douban")["dbcl2"] == '"1234:NEWsecret"', "logged out -> stored cookie untouched")
F["set"] = {}

# 被转去验证、别的 HTTP 错、连不上：这一轮停下，过一会儿再试
F["page"] = (302, "https://sec.douban.com/c?r=x", b"")
ok(douban_login.run(conn) == douban_login.RETRY and status()["state"] == "error" and "sec.douban.com" in status()["message"],
   f"redirected to challenge -> error, retry: {status()}")
F["page"] = (502, "", b"")
ok(douban_login.run(conn) == douban_login.RETRY and status()["state"] == "error", "HTTP 502 -> error, retry")
F["down"] = True
ok(douban_login.run(conn) == douban_login.RETRY and status()["state"] == "error", "network down -> error, retry")

# 真的 _open：不跟跳转，把 302 当成结果交回来；传到一半断掉的再连一次
import email.message, http.client
class Resp:
    status = 200
    def __init__(self, body, cut=False): self.body, self.cut = body, cut
    def __enter__(self): return self
    def __exit__(self, *a): return False
    @property
    def headers(self):
        m = email.message.Message(); m["Set-Cookie"] = 'dbcl2="9:Z"; Max-Age=60; Path=/'
        return m
    def read(self, n):
        if self.cut:
            raise http.client.IncompleteRead(b"half")
        return self.body
opened = []
class Opener:
    def __init__(self, plan): self.plan = plan
    def open(self, req, timeout):
        opened.append(req.get_header("Cookie"))
        step = self.plan.pop(0)
        if isinstance(step, Exception):
            raise step
        return step
dl = douban_login
dl.RECONNECT_PAUSE = 0
dl._no_redirect = Opener([Resp(b"", cut=True), Resp(b"<nav-user-account>")])
st, loc, body, got = real_open({"dbcl2": '"9:Y"', "bid": "B"})
ok(st == 200 and body == b"<nav-user-account>" and got["dbcl2"][0] == '"9:Z"' and len(opened) == 2 and opened[0] == 'dbcl2="9:Y"; bid=B',
   f"truncated body retried once, cookies sent: {opened}")
hdr = email.message.Message(); hdr["Location"] = "https://sec.douban.com/c?r=x"
dl._no_redirect = Opener([urllib.error.HTTPError(dl.HOME, 302, "Found", hdr, None)])
st, loc, body, got = real_open({"dbcl2": "x"})
ok(st == 302 and loc.startswith("https://sec.douban.com/"), f"redirect returned, not followed: {st} {loc}")
dl._no_redirect = Opener([TimeoutError("t"), TimeoutError("t")])
try:
    real_open({"dbcl2": "x"}); err = None
except dl.FetchError as e:
    err = str(e)
ok(err and err.startswith("连不上"), f"two failures -> FetchError: {err}")

conn.close()
env.finish()
