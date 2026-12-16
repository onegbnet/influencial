"""测后台填凭据、B站扫码登录和保活这一套：凭据存储（creds.py）、B站登录（bilibili_login.py，假的 B站接口）、
抓取进程的内网接口（inbox.py）和接口进程的转话（api.py），不联网（数据库用 PG 测试库）。用法：python3 be/test/test_creds.py"""

import hashlib, json, os, stat, sys, urllib.error, urllib.parse, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
json.dump(config, open(common.CONFIG_FILE, "w"))
import api, bilibili_login, creds, inbox, store

conn = store.connect(init=True)
os.makedirs(env.data / "secrets", exist_ok=True)
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.write_text("FLICKR_API_KEY=from-file\nBILIBILI_SESSDATA=file-sess\n")

# ---- 凭据存储 ----
ok(creds.get("FLICKR_API_KEY") == "from-file" and creds.get("YOUTUBE_API_KEY") == "", "no admin value -> falls back to the secrets file")
ok(creds.cookies("bilibili") == {"SESSDATA": "file-sess"} and creds.cookies("zhihu") == {}, "cookies fall back to the secrets file")
info = creds.info()
ok(info["flickr-key"] == {"source": "file"} and info["youtube-key"] == {"source": None} and info["bilibili-cookie"] == {"source": "file"},
   f"info says where each comes from: {info}")
jobs = creds.set_value("flickr-key", '  "from-admin"  ')
ok(jobs == ("flickr", "flickr_details") and creds.get("FLICKR_API_KEY") == "from-admin", "admin value wins, quotes and spaces trimmed")
ok(stat.S_IMODE(os.stat(creds.STORE).st_mode) == 0o600 and stat.S_IMODE(os.stat(creds.STORE.parent).st_mode) == 0o700,
   "store file 600, dir 700")
for bad, why in ((None, "not str"), ("   ", "empty"), ("a\nb", "newline"), ("x" * 5000, "too long")):
    try:
        creds.set_value("youtube-key", bad)
        ok(False, f"bad value rejected: {why}")
    except creds.BadValue:
        ok(True, f"bad value rejected: {why}")
for bad_id in ("bilibili-cookie", "nope"):
    try:
        creds.set_value(bad_id, "v")
        ok(False, f"{bad_id} not pasteable")
    except creds.BadValue:
        ok(True, f"{bad_id} not pasteable")
ok(creds.set_value("zhihu-cookie", "2|1:0|10:1|4:z_c0|x") == ("zhihu_video", "zhihu_login") and creds.cookies("zhihu") == {"z_c0": "2|1:0|10:1|4:z_c0|x"},
   "pasted z_c0 becomes the zhihu session")
info = creds.info()
ok(info["flickr-key"]["source"] == "admin" and info["flickr-key"]["via"] == "paste" and info["zhihu-cookie"]["source"] == "admin" and info["zhihu-cookie"]["via"] == "paste"
   and "from-admin" not in json.dumps(info) and "z_c0|x" not in json.dumps(info), "info never contains values")
ok(creds.sessdata_expires("abc%2C1767000000%2Cxyz") == 1767000000 and creds.sessdata_expires("plain") is None, "SESSDATA expiry parsed")

# ---- RSA-OAEP：用一对测试密钥加密再解开，按 OAEP 解码回原文 ----
TN = 0xcbf4b01cd0d37eb4e8e794d11e67dfd1422a9c7429ca0384d8cd33de57ab3898c76090b73dd4aec8062bd464acd41c80504cf821a840316cbc29904d06c549bfbc37a2883d1ae6d67c2df39f33d7846f5cfbec00816f10dce53e2b3dd41d3dfdd21c84cdeeab24a381b6c4a62293e392892819ea2eac920c2175ecd35d8f65fd
TD = 0xc8d26bbe53d88bc0723be48a6c17f787c250d6b0829d490dbbb381c90225b39aab6667d825e78f19a109f31e1616dce1732ff67a9d8267a81b3609c1ee52c02369a810d8c41b0d6f35924c2ebeab28e9be9bd0bd8000a5e04b34005d15949ee9d41a0b370d50e66391ffb7c83e5d5ef78fc01c90e819ab3277afcf1e347ef141
def oaep_decrypt(c, n, d):
    k = (n.bit_length() + 7) // 8
    em = pow(int.from_bytes(c, "big"), d, n).to_bytes(k, "big")
    ms, mdb = em[1:33], em[33:]
    seed = bytes(a ^ b for a, b in zip(ms, bilibili_login._mgf1(mdb, 32)))
    db = bytes(a ^ b for a, b in zip(mdb, bilibili_login._mgf1(seed, k - 33)))
    assert em[0] == 0 and db[:32] == hashlib.sha256(b"").digest()
    rest = db[32:].lstrip(b"\x00")
    assert rest[0] == 1
    return rest[1:]
ct = bilibili_login.oaep_encrypt(b"refresh_1730000000000", TN, 65537)
ok(len(ct) == 128 and oaep_decrypt(ct, TN, TD) == b"refresh_1730000000000", "OAEP round trip with a test key")
n, e = bilibili_login.public_numbers(bilibili_login.PUBLIC_KEY)
ok(n.bit_length() == 1024 and e == 65537 and len(bilibili_login.correspond_path(1730000000000)) == 256, "bilibili key parsed, path is 128 bytes hex")

# ---- 假的 B站：扫码和续期 ----
B = {"poll": [], "info": {"code": 0, "data": {"refresh": False}}, "refresh_code": 0, "calls": []}
# www.bilibili.com 的网页总是回 gzip：解压后才找得到 refresh_csrf
import gzip, zlib
page = b'<html><div id="1-name">rcsrf</div></html>'
ok(bilibili_login._decoded(gzip.compress(page), "gzip", "/correspond/1/x") == page
   and bilibili_login._decoded(zlib.compress(page), "deflate", "/x") == page
   and bilibili_login._decoded(page, None, "/x") == page, "gzip / deflate / plain bodies decoded")
for bad, enc in ((b"not gzip", "gzip"), (page, "br")):
    try:
        bilibili_login._decoded(bad, enc, "/x")
        ok(False, f"{enc} should fail")
    except bilibili_login.FetchError:
        ok(True, f"bad or unknown encoding ({enc}) -> FetchError")
try:
    bilibili_login._decoded(gzip.compress(b"a" * (bilibili_login.LIMIT + 10)), "gzip", "/x")
    ok(False, "oversized after decompression should fail")
except bilibili_login.FetchError:
    ok(True, "oversized after decompression -> FetchError")


def fake_request(url, cookies=None, form=None):
    u = urllib.parse.urlparse(url)
    q = dict(urllib.parse.parse_qsl(u.query))
    B["calls"].append((u.path, q, dict(cookies or {}), dict(form or {})))
    if u.path.endswith("/qrcode/generate"):
        return json.dumps({"code": 0, "data": {"url": "https://account.bilibili.com/h5/account-h5/auth/scan-web?qrcode_key=K1", "qrcode_key": "K1"}}).encode(), {}
    if u.path.endswith("/qrcode/poll"):
        assert q["qrcode_key"] == "K1"
        code = B["poll"].pop(0)
        if code != 0:
            return json.dumps({"code": 0, "data": {"code": code, "message": "x", "url": "", "refresh_token": ""}}).encode(), {}
        url_ = ("https://passport.biligame.com/x/passport-login/web/crossDomain?DedeUserID=200000002&DedeUserID__ckMd5=ck&Expires=1"
                "&SESSDATA=s1%2C1767000000%2Cab&bili_jct=j1&gourl=https%3A%2F%2Fwww.bilibili.com")
        return json.dumps({"code": 0, "data": {"code": 0, "url": url_, "refresh_token": "rt1"}}).encode(), {"sid": "sid1"}
    if u.path.endswith("/cookie/info"):
        assert q["csrf"] == cookies["bili_jct"]
        return json.dumps(B["info"]).encode(), {}
    if u.path.startswith("/correspond/1/"):
        assert len(u.path.rsplit("/", 1)[1]) == 256
        return b'<html><div id="1-name">rcsrf</div></html>', {}
    if u.path.endswith("/cookie/refresh"):
        assert form == {"csrf": "j1", "refresh_csrf": "rcsrf", "source": "main_web", "refresh_token": "rt1"}, form
        if B["refresh_code"]:
            return json.dumps({"code": B["refresh_code"], "message": "账号未登录"}).encode(), {}
        return json.dumps({"code": 0, "data": {"refresh_token": "rt2"}}).encode(), {"SESSDATA": "s2%2C1768000000%2Ccd", "bili_jct": "j2"}
    if u.path.endswith("/confirm/refresh"):
        assert form == {"csrf": "j2", "refresh_token": "rt1"} and cookies["SESSDATA"].startswith("s2"), (form, cookies)
        return b'{"code":0}', {}
    raise AssertionError(url)
bilibili_login._request = fake_request
def bstatus(): return store.job_statuses(conn)[bilibili_login.JOB]

ok(bilibili_login.run(conn) is None and bstatus()["state"] == "need_login" and "扫码" in bstatus()["message"],
   "keepalive without QR session -> need_login")
q = bilibili_login.qr_start()
ok(q["url"].startswith("https://account.bilibili.com/") and q["id"] and "K1" not in q["id"], "qr start gives url and an opaque id")
B["poll"] = [86101, 86090, 0]
ok(bilibili_login.qr_poll(q["id"], conn)["state"] == "waiting", "not scanned -> waiting")
ok(bilibili_login.qr_poll(q["id"], conn)["state"] == "scanned", "scanned -> scanned")
r = bilibili_login.qr_poll(q["id"], conn)
s = creds.session("bilibili")
ok(r == {"state": "done", "account": "200000002", "expires_at": 1767000000}, f"confirmed -> done: {r}")
ok(s["cookies"] == {"SESSDATA": "s1%2C1767000000%2Cab", "bili_jct": "j1", "DedeUserID": "200000002", "DedeUserID__ckMd5": "ck", "sid": "sid1"}
   and s["refresh_token"] == "rt1" and s["via"] == "qr", "session saved: raw cookie values, refresh token")
ok(bstatus()["state"] == "ok" and "200000002" in bstatus()["message"], "keepalive status ok right after login")
ok(creds.cookies("bilibili")["SESSDATA"].startswith("s1"), "QR session wins over file SESSDATA")
ok(bilibili_login.qr_poll(q["id"], conn)["state"] == "expired", "used id is gone")
ok(bilibili_login.qr_poll("nope", conn)["state"] == "expired", "unknown id -> expired")

set_at = s["set_at"]
ok(bilibili_login.run(conn) is None and bstatus()["state"] == "ok" and "还不用续期" in bstatus()["message"], "no refresh needed -> ok")
B["info"] = {"code": 0, "data": {"refresh": True}}
B["calls"].clear()
ok(bilibili_login.run(conn) is None and bstatus()["state"] == "ok" and "续期了" in bstatus()["message"], f"refresh -> ok: {bstatus()}")
s = creds.session("bilibili")
ok(s["cookies"]["SESSDATA"].startswith("s2") and s["cookies"]["bili_jct"] == "j2" and s["cookies"]["DedeUserID"] == "200000002"
   and s["refresh_token"] == "rt2" and s["via"] == "refresh" and s["expires_at"] == 1768000000 and s["set_at"] == set_at and s.get("refreshed_at"),
   "refreshed session saved, login time kept")
ok([c[0].rsplit("/", 1)[-1] if not c[0].startswith("/correspond") else "correspond" for c in B["calls"]]
   == ["info", "correspond", "refresh", "refresh"], f"refresh flow order: {[c[0] for c in B['calls']]}")
# 再续一次时用的是新的那套
creds.put_session("bilibili", {**creds.session("bilibili"), "cookies": {**s["cookies"], "bili_jct": "j1"}, "refresh_token": "rt1", "via": "refresh"})
B["refresh_code"] = -101
ok(bilibili_login.run(conn) is None and bstatus()["state"] == "auth_invalid" and "扫码" in bstatus()["message"], "logged out -> auth_invalid")
B["info"] = {"code": -101, "message": "账号未登录"}
ok(bilibili_login.run(conn) is None and bstatus()["state"] == "auth_invalid", "cookie/info -101 -> auth_invalid")

# ---- 抓取进程的内网接口 ----
srv = inbox.start(conn, port=0)
ibase = f"http://127.0.0.1:{srv.server_address[1]}"
token = store.kv_get(conn, inbox.TOKEN_KEY)
def call(base, method, path, body=None, tok=None):
    h = {"Authorization": f"Bearer {tok}"} if tok else {}
    data = json.dumps(body).encode() if body is not None else None
    if data:
        h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, data=data, method=method, headers=h), timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")
ok(token and len(token) > 30, "inbox token written to kv")
ok(call(ibase, "GET", "/creds")[0] == 401 and call(ibase, "GET", "/creds", tok="wrong")[0] == 401, "inbox needs the token")
store.kv_set(conn, "last_run:youtube", 123)
store.kv_set(conn, "retry_at:youtube", 456)
st, out = call(ibase, "PUT", "/creds/youtube-key", {"value": "yt-new"}, token)
ok(st == 200 and out == {"ok": True, "jobs": ["youtube"]} and creds.get("YOUTUBE_API_KEY") == "yt-new", "inbox stores a pasted key")
ok(store.kv_get(conn, "last_run:youtube") is None and store.kv_get(conn, "retry_at:youtube") is None, "pasted key wakes its job")
st, out = call(ibase, "PUT", "/creds/youtube-key", {"value": ""}, token)
ok(st == 400 and out["error"] == "bad_value", "empty value -> 400")
ok(call(ibase, "PUT", "/creds/bilibili-cookie", {"value": "x"}, token)[0] == 400, "bilibili cookie not pasteable via inbox")
st, out = call(ibase, "GET", "/creds", tok=token)
ok(st == 200 and out["youtube-key"]["source"] == "admin" and "yt-new" not in json.dumps(out), "inbox info without values")

# ---- 接口进程转话 ----
# 线上两个容器各有各的句柄；测试里共用一份凭证文件，接口进程那份配成只读（往数据源库写就报错），内网接口另用可写的连接。
import psycopg, types
inbox.store = types.SimpleNamespace(connect=lambda: psycopg.connect(), kv_del=store.kv_del, kv_set=store.kv_set)
config["inbox"]["url"] = ibase
json.dump(config, open(common.CONFIG_FILE, "w"))
HANDLE = env.extra_schema("PREVIEW_") + env.source_readonly()
SECRETS.write_text("INFLUENCIAL_PREVIEW_API_TOKEN=rtok\nINFLUENCIAL_PREVIEW_ADMIN_TOKEN=atok\n" + HANDLE)
asrv = api.start(port=0)
abase = f"http://127.0.0.1:{asrv.server_address[1]}"
ok(call(abase, "GET", "/v1/admin/creds")[0] == 401 and call(abase, "GET", "/v1/admin/creds", tok="rtok")[0] == 401, "relay needs the admin token")
st, out = call(abase, "GET", "/v1/admin/creds", tok="atok")
ok(st == 200 and out["youtube-key"]["source"] == "admin", f"relay GET creds: {st}")
st, out = call(abase, "PUT", "/v1/admin/creds/zhihu-secret", {"value": "zs"}, "atok")
ok(st == 200 and creds.get("ZHIHU_ACCESS_SECRET") == "zs", "relay PUT stores in the crawler")
st, out = call(abase, "PUT", "/v1/admin/creds/zhihu-secret", {"value": " "}, "atok")
ok(st == 400 and out["error"] == "bad_value", "relay passes 400 through")
B["poll"] = [86038]
st, out = call(abase, "POST", "/v1/admin/login/bilibili", {}, "atok")
ok(st == 200 and out["url"].startswith("https://account.bilibili.com/"), "relay starts a QR login")
st, out = call(abase, "GET", f"/v1/admin/login/bilibili/{urllib.parse.quote(out['id'])}", tok="atok")
ok(st == 200 and out == {"state": "expired"}, "relay polls a QR login")
store.kv_set(conn, inbox.TOKEN_KEY, "stale")
ok(call(abase, "GET", "/v1/admin/creds", tok="atok")[0] == 401, "stale inbox token -> crawler says 401")
config["inbox"]["url"] = "http://127.0.0.1:9"
json.dump(config, open(common.CONFIG_FILE, "w"))
st, out = call(abase, "GET", "/v1/admin/creds", tok="atok")
ok(st == 502 and out["error"] == "crawler_unreachable", "crawler down -> 502")

srv.shutdown()
asrv.shutdown()
conn.close()
env.finish()
