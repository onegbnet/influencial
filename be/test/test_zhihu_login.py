"""用假的知乎测 zhihu_login.run（知乎网页登录的保活）：换发了 z_c0 就存下、没换发不动、删 cookie 的不跟、没登录、被拦、连不上，
和 Set-Cookie 到期时间的解析。不联网（数据库用 PG 测试库）。用法：python3 be/test/test_zhihu_login.py"""

import json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
json.dump(json.load(open(APP / "config.example.json")), open(common.CONFIG_FILE, "w"))
import creds, store, zhihu_login

conn = store.connect(init=True)
os.makedirs(env.data / "secrets", exist_ok=True)
(env.data / "secrets" / "influencial.env").write_text("")
def status(): return store.job_statuses(conn)[zhihu_login.JOB]

F = {"home": {}, "me": (200, {"id": "abc"}), "calls": [], "down": False}
def fake_open(url, cookies, accept):
    if F["down"]:
        raise zhihu_login.FetchError("连不上（假的）")
    F["calls"].append((url, dict(cookies)))
    if url == zhihu_login.HOME:
        return 200, b"<html></html>", F["home"]
    st, body = F["me"]
    return st, json.dumps(body).encode(), F.pop("me_cookies", {})
zhihu_login._open = fake_open

ok(zhihu_login.run(conn) is None and status()["state"] == "no_secret" and not F["calls"], "no cookie -> no_secret, no request")

creds.set_value("zhihu-cookie", "OLD")
set_at = creds.session("zhihu")["set_at"]
saved_at = creds.session("zhihu")["saved_at"]
# 没换发：不写凭据文件
ok(zhihu_login.run(conn) is None and status()["state"] == "ok" and "没换发" in status()["message"], f"no new z_c0 -> ok: {status()}")
ok(creds.session("zhihu")["saved_at"] == saved_at and F["calls"][0][1] == {"z_c0": "OLD"}, "nothing changed -> store untouched, sent the cookie")

# 换发了：z_c0 换上、到期记下，另外的 cookie 一起存；删 cookie 的（空值、已过期）不跟
F["home"] = {"z_c0": ("NEW", 1800000000), "d_c0": ("D1", None), "_xsrf": ("", None), "BEC": ("gone", 1000), "q_c1": ("Q1", None)}
F["me_cookies"] = {"q_c1": ("Q2", None)}
F["calls"].clear()
ok(zhihu_login.run(conn) is None and status()["state"] == "ok" and "换发了新的 z_c0" in status()["message"] and "d_c0" in status()["message"],
   f"new z_c0 -> ok: {status()}")
s = creds.session("zhihu")
ok(status()["message"].count("q_c1") == 1, "a cookie set by both requests is named once")
ok(s["cookies"] == {"z_c0": "NEW", "d_c0": "D1", "q_c1": "Q2"} and s["via"] == "refresh" and s["expires_at"] == 1800000000 and s.get("refreshed_at")
   and s["set_at"] == set_at, f"renewed cookie saved, deletions ignored, login time kept: {s['cookies'].keys()}")
ok(F["calls"][1][1]["z_c0"] == "NEW", "api/v4/me asked with the new cookie")
ok(s["expires_estimated"] is False, "expiry from Set-Cookie is not an estimate")

# 知乎没发带到期的 z_c0：按 z_c0 里的签发时间加 180 天推算；离到期不到 14 天就提醒重新填
F["home"] = {}
issued = common.now() - 100 * 86400
creds.set_value("zhihu-cookie", f"2|1:0|10:{issued}|4:z_c0|8:abcdefgh|sig")
ok(zhihu_login.run(conn) is None and status()["state"] == "ok" and "推算" in status()["message"]
   and creds.session("zhihu")["expires_at"] == issued + zhihu_login.LIFETIME and creds.session("zhihu")["expires_estimated"] is True,
   f"expiry estimated from issue time: {status()}")
creds.set_value("zhihu-cookie", f"2|1:0|10:{common.now() - 170 * 86400}|4:z_c0|8:abcdefgh|sig")
ok(zhihu_login.run(conn) is None and status()["state"] == "need_login" and "快到期" in status()["message"], f"near expiry -> need_login: {status()}")
ok("NEW" not in status()["message"] and "D1" not in status()["message"], "status has names, not values")

F["home"] = {}
F["me"] = (401, {"error": {"code": 100, "message": "请登录", "need_login": True}})
ok(zhihu_login.run(conn) is None and status()["state"] == "auth_invalid" and "后台" in status()["message"], "logged out -> auth_invalid")
F["me"] = (403, {"error": {"code": 40362, "message": "风控"}})
ok(zhihu_login.run(conn) == zhihu_login.RETRY and status()["state"] == "error" and "拦" in status()["message"], "blocked -> error, retry")
F["down"] = True
ok(zhihu_login.run(conn) == zhihu_login.RETRY and status()["state"] == "error", "network down -> error, retry")

t = common.now()
ok(creds.cookie_expiry([" Path=/", " Max-Age=100"]) in (t + 100, t + 101), "Max-Age wins")
ok(creds.cookie_expiry([" expires=Thu, 24 Apr 2027 08:00:00 GMT", " Domain=.zhihu.com"]) == 1808553600, "Expires parsed")
ok(creds.cookie_expiry([" Path=/"]) is None, "session cookie has no expiry")

conn.close()
env.finish()
