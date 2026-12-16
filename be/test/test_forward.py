"""测站外统计的转发：发什么、什么时候发、失败重试、后台接口，不联网（Umami 和 GA4 是本地假的）。用法：python3 be/test/test_forward.py"""

import json, os, sys, threading, urllib.error, urllib.request, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
import api, forward, store, visits

# 假的 Umami 和 GA4
got = {"umami": [], "ga4": [], "debug": [], "urls": []}
mode = {"status": 200, "umami_errors": False}


class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        got["urls"].append(self.path)
        out, code = {}, mode["status"]
        if self.path.startswith("/api/batch"):
            if code == 200:
                got["umami"] += [e["payload"] for e in body]
                out = {"size": len(body), "processed": len(body), "errors": 0, "details": []}
                if mode["umami_errors"]:
                    out.update(errors=1, details=[{"index": 0, "response": {}}])
        elif self.path.startswith("/debug"):
            got["debug"].append(body)
            out = {"validationMessages": [{"fieldPath": "events", "description": "不对劲"}]}
        elif code == 200:
            got["ga4"].append(body)
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=fake.serve_forever, daemon=True).start()
FAKE = f"http://127.0.0.1:{fake.server_address[1]}"

conf = json.load(open(APP / "config.example.json"))
conf["analytics"].update(umami={"url": FAKE, "websites": {"prod": "site-prod", "preview": ""}},
                         ga4={"collect_url": FAKE + "/mp/collect", "debug_url": FAKE + "/debug/mp/collect"})


def save_conf():
    json.dump(conf, open(common.CONFIG_FILE, "w"))


save_conf()
conn = store.connect(init=True)
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
os.makedirs(env.data / "secrets", exist_ok=True)
HANDLE = env.extra_schema("PROD_") + env.source_readonly()
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + HANDLE)
sconn = store.connect_site("prod")


def call(method, path, body=None, token="adm"):
    h = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers=h, method=method), timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


clock = [1_800_000_000]
visits.now = forward.now = lambda: clock[0]
HOST = "dev.example.pages.dev"
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"


def visit(path="/", ip="1.2.3.4", ref="", **enrich):
    vid = str(uuid.uuid4())
    visits.create(sconn, {"id": vid, "host": HOST, "path": path, "query": "", "referrer": ref, "ip": ip, "ua": UA,
                          "language": "zh-CN,zh;q=0.9"})
    if enrich:
        visits.enrich(sconn, vid, enrich)
    return vid


def shown(vid, via="load"):
    visits.add_impressions(sconn, {"visit_id": vid, "host": HOST, "via": via, "scope": "media", "items": [
        {"kind": "book", "id": "1", "label": "示例书甲", "href": "/to/douban/book/1", "section": "works", "variant": "featured"},
        {"kind": "flickr", "id": "2", "label": "照片", "href": "/photo/2", "section": "media"}]})


def run():
    for k in got:
        got[k].clear()
    forward.run_site("prod")


# 开启前的数据不发
visit()
clock[0] += 10
s, out = call("PUT", "/v1/admin/forward", {"measurement_id": "g-test1234", "api_secret": "s3cret_value"})
ok(s == 200, f"set ga4: {out}")
ok((env.data / "creds" / "analytics.json").stat().st_mode & 0o777 == 0o600, "creds file is 600")
run()
ok(not got["umami"] and not got["ga4"], "nothing from before enabling")
ok(call("PUT", "/v1/admin/forward", {"measurement_id": "UA-1", "api_secret": "s3cret_value"})[0] == 400, "bad id rejected")
ok(call("PUT", "/v1/admin/forward", {"measurement_id": "G-TEST9999", "api_secret": ""})[0] == 200
   and forward.ga4_creds("prod")["api_secret"] == "s3cret_value", "blank secret keeps the old one")
ok(forward.ga4_creds("preview") == {}, "sites are separate")

clock[0] += 10
home = visit(s=390, tp=5, b=0, t="首页")
shown(home)
bot = visit(ip="9.9.9.9", s=1000, b=153)
shown(bot)
run()
ok(not got["umami"] and not got["ga4"], "too young to send")

clock[0] += 150
run()
ok([p.get("name") for p in got["umami"]] == ["view_item_list", "view_item_list"], f"impressions first, visit waits for duration: {got['umami']}")
ok(all(p["ip"] == "1.2.3.4" and p["website"] == "site-prod" and p["userAgent"] == UA for p in got["umami"]), "ip, ua, website")
g = got["ga4"]
ok(len(g) == 1 and g[0]["events"][0]["name"] == "view_item_list" and len(g[0]["events"][0]["params"]["items"]) == 2
   and g[0]["ip_override"] == "1.2.3.4" and g[0]["events"][0]["params"]["via"] == "load", f"one view_item_list, bots excluded: {g}")
ok("measurement_id=G-TEST9999" in "".join(got["urls"]), "measurement id in url")

visits.enrich(sconn, home, {"d": 42})
clock[0] += 5
click = visit(path="/to/douban/book/1", ref=f"https://{HOST}/", s=390, b=0, d=1)
clock[0] += 150
run()
names = [p.get("name", "pageview") for p in got["umami"]]
ok(names == ["pageview", "leave", "pageview", "select_item", "leave"], f"umami visit events: {names}")
ok(got["umami"][1]["timestamp"] - got["umami"][0]["timestamp"] == 42, "leave at created + duration")
ev = [[e["name"] for e in b["events"]] for b in got["ga4"]]
ok(ev == [["page_view"], ["page_view", "select_item"]], f"ga4 events: {ev}")
first, second = got["ga4"]
ok(first["events"][0]["params"]["engagement_time_msec"] == 42000 and first["client_id"] == second["client_id"]
   and first["events"][0]["params"]["session_id"] == second["events"][0]["params"]["session_id"], "duration and session")
ok(all(p.isdigit() for p in first["client_id"].split(".")) and first["client_id"].count(".") == 1, "client_id is number.number")
ok(second["events"][1]["params"]["items"][0]["item_id"] == "book:1", "clicked item")
ok(second["events"][0]["params"]["page_referrer"] == f"https://{HOST}", "referrer")
run()
ok(not got["umami"] and not got["ga4"], "never twice")

# 换一批
shown(home, "refresh")
clock[0] += 150
run()
u = got["umami"]
ok([p["name"] for p in u] == ["home_refresh", "view_item_list", "view_item_list"] and u[0]["data"]["scope"] == "media"
   and u[0]["data"]["cards"] == "book/featured:1, flickr:2" and u[1]["data"]["variant"] == "featured" and [u[1]["data"]["type"], u[2]["data"]["type"]] == ["book/featured", "flickr"]
   and len({p["data"]["batch"] for p in u}) == 1, f"umami refresh: {[p['data'] for p in u]}")
e = got["ga4"][0]["events"]
ok([x["name"] for x in e] == ["home_refresh", "view_item_list"] and e[0]["params"]["scope"] == "media" and e[0]["params"]["card_count"] == 2
   and e[1]["params"]["items"][0]["item_variant"] == "featured" and e[1]["params"]["items"][0]["item_category2"] == "works"
   and "item_variant" not in e[1]["params"]["items"][1], f"ga4 refresh: {e}")

# 取满上限时不把一批拆开
conf["analytics"]["batch"] = 3
save_conf()
shown(home, "refresh")
shown(home, "refresh")
clock[0] += 150
run()
ok([p["name"] for p in got["umami"]].count("home_refresh") == 1 and len(got["umami"]) == 3, f"whole batches only: {len(got['umami'])}")
run()
ok([p["name"] for p in got["umami"]].count("home_refresh") == 1 and len(got["umami"]) == 3, "next round sends the rest")
conf["analytics"]["batch"] = 200
save_conf()

# 访问跟展示一起记；换一批的统计
vid = str(uuid.uuid4())
rec = {"id": vid, "host": HOST, "path": "/", "ip": "5.5.5.5", "ua": UA}
visits.add_impressions(sconn, {"visit_id": vid, "host": HOST, "via": "load", "visit": rec, "scope": "media",
                               "items": [{"kind": "zhihu", "id": "answer:1", "variant": "hot", "section": "updates"}]})
ok(sconn.execute("SELECT COUNT(*) AS n FROM visits WHERE id = %s", (vid,)).fetchone()["n"] == 1
   and sconn.execute("SELECT scope FROM impressions WHERE visit_id = %s", (vid,)).fetchone()["scope"] == "", "visit recorded with impressions")
sconn.commit()
st = visits.impression_stats(sconn, {"startTimestamp": ["2027-01-01T00:00:00Z"], "endTimestamp": ["2028-01-01T00:00:00Z"]}, HOST)
sconn.commit()
ok(st["refreshes"] == [{"scope": "media", "times": 3, "sessions": 1}] and len(st["recent_refreshes"]) == 3
   and st["recent_refreshes"][0]["cards"][0]["variant"] == "featured", f"refresh stats: {st['refreshes']}")
ok(next(i for i in st["items"] if i["kind"] == "zhihu")["variants"] == {"hot": 1}, "variants per item")
clock[0] += 150
run()

# 失败重试、过期放弃
visit(s=390, b=0, d=3)
clock[0] += 150
mode["status"] = 500
run()
st = call("GET", "/v1/admin/forward")[1]["targets"]
ok(st["umami"]["error"] == "HTTP 500" and st["umami"]["pending"] == 1 and st["ga4"]["pending"] == 1, f"pending after failure: {st}")
ok("s3cret" not in json.dumps(st) and st["ga4"]["measurement_id"] == "G-TEST9999", "secret never returned")
mode["status"], mode["umami_errors"] = 200, True
run()
ok(call("GET", "/v1/admin/forward")[1]["targets"]["umami"]["pending"] == 1, "rejected rows stay pending")
mode["umami_errors"] = False
run()
ok(len(got["umami"]) == 2 and call("GET", "/v1/admin/forward")[1]["targets"]["umami"]["pending"] == 0, "retried")
visit(s=390, b=0, d=3)
clock[0] += 73 * 3600
run()
ok(not got["umami"] and call("GET", "/v1/admin/forward")[1]["targets"]["umami"]["pending"] == 0, "too old is dropped")

# 没跑脚本的不用等停留时长
visit()
clock[0] += 150
run()
ok([p.get("name") for p in got["umami"]] == [None], "no-js visit sent after the delay")

# 校验接口
s, out = call("POST", "/v1/admin/forward/check", {})
ok(s == 200 and "events 不对劲" in out["messages"], f"check: {out}")

ok(forward.clip("中" * 50, 100) == "中" * 33 and forward.clip("a" * 120, 100) == "a" * 100, "clip by utf-8 bytes")

bare = visits.parse_ua("SomethingElse/1.0")
dev = forward.ga4_body(sconn, {**sconn.execute("SELECT * FROM visits LIMIT 1").fetchone(), **bare}, 1, [])["device"]
sconn.commit()
ok(dev["model"] == "(not set)" and dev["browser"] == "(not set)", f"device always has model and browser: {dev}")

ok([forward.ga4_text(s, 100) for s in ("2019", " 1e5 ", "0x1A", "2019年", "true")] == ["#2019", "#1e5", "#0x1A", "2019年", "true"],
   "numeric-looking text gets a #")

many = [{"kind": "book", "variant": "list", "item_id": str(10_000_000 + n)} for n in range(60)]
parts = forward.card_list(many)
ok(len(parts) > 1 and list(parts)[:2] == ["cards", "cards_2"] and all(len(v) <= 500 for v in parts.values())
   and ", ".join(parts.values()).split(", ") == [f"book/list:{10_000_000 + n}" for n in range(60)], f"nothing cut off: {list(parts)}")

# 关掉
ok(call("PUT", "/v1/admin/forward", {"measurement_id": "", "api_secret": ""})[0] == 200, "clear ga4")
conf["analytics"]["umami"]["websites"]["prod"] = ""
save_conf()
visit()
clock[0] += 150
run()
ok(not got["umami"] and not got["ga4"], "nothing when unconfigured")

sconn.close()
conn.close()
srv.shutdown()
fake.shutdown()
env.finish()
