"""测访问统计：记录、补充、各个统计视图和 API 的鉴权，不联网（数据库用 PG 测试库）。用法：python3 be/test/test_visits.py"""

import json, os, sys, urllib.error, urllib.request, uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
json.dump(json.load(open(APP / "config.example.json")), open(common.CONFIG_FILE, "w"))
import api, store, visits

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
WIN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15"
ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 7 Build/UQ1A) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Mobile Safari/537.36"
EDGE = WIN + " Edg/129.0.0.0"

# 浏览器、系统、设备
p = visits.parse_ua(IPHONE)
ok((p["browser"], p["browser_version"], p["os"], p["os_version"], p["device_type"], p["device_model"])
   == ("Safari", "17", "iOS", "17.0", "mobile", "iPhone"), f"iphone: {p}")
p = visits.parse_ua(WIN)
ok((p["browser"], p["os"], p["os_version"], p["device_type"]) == ("Chrome", "Windows", "10.0", "desktop"), f"windows: {p}")
ok(visits.parse_ua(EDGE)["browser"] == "Edge", "edge before chrome")
p = visits.parse_ua(ANDROID)
ok((p["os"], p["os_version"], p["device_type"], p["device_model"]) == ("Android", "14", "mobile", "Pixel 7"), f"android: {p}")
ok(visits.parse_ua("")["device_type"] == "desktop", "empty ua")
# 会话哈希跟 logflare 的 JS 版一致（对照值是用 node 跑原版 computeSession 算的）
ok(visits.session_hash("1.2.3.4", "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)") == "9j1xhx"
   and visits.session_hash("2001:db8::1", "中文 UA 😀") == "cbw4at" and visits.session_hash("", "") == "3g",
   "session hash matches logflare's JS")
ok(visits.normalize_ref("https://www.google.com/search/") == ("www.google.com/search", "h")
   and visits.normalize_ref("http://x.cn/a?b=1") == ("x.cn/a", "o") and visits.normalize_ref("") == ("", "")
   and visits.normalize_ref("https://example.org/admin/settings") == ("", ""), "referrer normalized; admin pages are not referrers")

conn = store.connect(init=True)
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
os.makedirs(env.data / "secrets", exist_ok=True)
HANDLE = env.extra_schema("PROD_") + env.source_readonly()
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + HANDLE)
sconn = store.connect_site("prod")


def call(method, path, body=None, token="adm"):
    h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers=h, method=method), timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


clock = [int(datetime(2026, 10, 19, 1, 0, tzinfo=timezone.utc).timestamp())]   # 北京时间 2026-10-19 09:00，周一
visits.now = lambda: clock[0]
CF = {"country": "CN", "region": "Shanghai", "city": "Shanghai", "timezone": "Asia/Shanghai", "asn": 4134,
      "asOrganization": "China Telecom", "colo": "HKG", "latitude": "31.2", "longitude": "121.4"}


def visit(path="/", ip="1.1.1.1", ua=IPHONE, ref="", cf=CF, query="", at=None, host="dev.example.pages.dev", **extra):
    if at is not None:
        clock[0] = at
    vid = str(uuid.uuid4())
    s, out = call("POST", "/v1/admin/visits", {"id": vid, "host": host, "path": path, "query": query, "referrer": ref, "ip": ip, "ua": ua,
                                               "language": "zh-CN,zh;q=0.9", "cf": cf})
    assert s == 200, out
    return vid


# 鉴权：/v1/admin/ 下读写都只认管理令牌
ok(call("POST", "/v1/admin/visits", {"id": str(uuid.uuid4())}, token="tok")[0] == 401, "read token cannot record visits")
ok(call("GET", "/v1/admin/stats?metric=range", token="tok")[0] == 401, "read token cannot read stats")
ok(call("POST", "/v1/admin/visits", {"id": "x"})[0] == 400, "bad id -> 400")

# 记录 + 补充
t0 = clock[0]
a = visit("/", ip="1.1.1.1", ref="https://www.google.com/search?q=owner")
row = sconn.execute("SELECT * FROM visits WHERE id = %s", (a,)).fetchone()
ok(row["first_visit"] and not row["js"] and row["ref"] == "www.google.com/search" and row["browser"] == "Safari"
   and row["country"] == "CN" and row["asn"] == 4134 and abs(row["latitude"] - 31.2) < 1e-9 and row["language"] == "zh-CN"
   and row["ip"] == "1.1.1.1" and row["ua"] == IPHONE, f"recorded: {dict(row)}")
s, out = call("PUT", f"/v1/admin/visits/{a}", {"s": 390, "tp": 5, "b": 0, "t": "示例的世界"})
row = sconn.execute("SELECT js, width, touch, bot, title FROM visits WHERE id = %s", (a,)).fetchone()
ok(s == 200 and out == {"matched": True} and row["js"] and row["width"] == 390 and row["touch"] == 5 and row["bot"] == 0
   and row["title"] == "示例的世界", f"enriched: {dict(row)}")
call("PUT", f"/v1/admin/visits/{a}", {"d": 42})
call("PUT", f"/v1/admin/visits/{a}", {"d": 999999})
ok(sconn.execute("SELECT duration FROM visits WHERE id = %s", (a,)).fetchone()["duration"] == 42, "duration set, absurd value ignored")
ok(call("PUT", f"/v1/admin/visits/{uuid.uuid4()}", {"s": 1})[1] == {"matched": False}, "unknown visit not matched")
# iPadOS 用 macOS 的 UA，靠触屏点数认出来
ipad = visit("/", ip="2.2.2.2", ua=MAC)
call("PUT", f"/v1/admin/visits/{ipad}", {"s": 1024, "tp": 5})
row = sconn.execute("SELECT os, device_type, device_model FROM visits WHERE id = %s", (ipad,)).fetchone()
ok((row["os"], row["device_type"], row["device_model"]) == ("iPadOS", "tablet", "iPad"), f"ipad detected: {dict(row)}")
# 一天以前的访问改不动
old = visit("/", ip="9.9.9.9", at=t0 - 2 * 86400)
clock[0] = t0
ok(call("PUT", f"/v1/admin/visits/{old}", {"s": 1})[1] == {"matched": False}, "visits older than a day are not enrichable")
sconn.execute("DELETE FROM visits WHERE id = %s", (old,)); sconn.commit()
# 同一会话第二次不是首次访问；脚本认出的自动化浏览器不进统计
b2 = visit("/books", ip="1.1.1.1", at=t0 + 60)
ok(not sconn.execute("SELECT first_visit FROM visits WHERE id = %s", (b2,)).fetchone()["first_visit"], "same session -> not first visit")
botv = visit("/", ip="3.3.3.3", ua=WIN, at=t0 + 120)
call("PUT", f"/v1/admin/visits/{botv}", {"s": 1280, "b": 153})

# 再造一些访问：Windows 从微博来的两页、安卓直接访问一页（没跑脚本）、美国一个 Edge
w1 = visit("/", ip="4.4.4.4", ua=WIN, ref="https://weibo.com/u/1", cf={**CF, "city": "Beijing", "region": "Beijing", "asOrganization": "China Unicom", "asn": 4837}, at=t0 + 600)
call("PUT", f"/v1/admin/visits/{w1}", {"s": 1920, "d": 30})
w2 = visit("/quotes", ip="4.4.4.4", ua=WIN, ref="https://example.org/", cf={**CF, "city": "Beijing", "region": "Beijing"}, at=t0 + 700)
call("PUT", f"/v1/admin/visits/{w2}", {"s": 1920})
visit("/", ip="5.5.5.5", ua=ANDROID, at=t0 + 800, query="?utm_source=wechat")
us = visit("/", ip="6.6.6.6", ua=EDGE, cf={"country": "US", "city": "Ashburn", "timezone": "America/New_York"}, at=t0 + 900)
call("PUT", f"/v1/admin/visits/{us}", {"s": 1440})
# 前一天同一时段：给「跟上一段比」用
visit("/", ip="7.7.7.7", ua=WIN, at=t0 - 86400 + 300)
# 正式站的一次访问：统计按站点分开，预览站的统计里不该有它
visit("/", ip="8.8.8.8", ua=WIN, at=t0 + 1000, host="Example.ORG")
clock[0] = t0 + 3600


def stats(metric, start=t0, end=t0 + 3599, **params):
    qs = "&".join(f"{k}={v}" for k, v in params.items())
    return call("GET", f"/v1/admin/stats?metric={metric}&startTimestamp={visits._iso(start)}&endTimestamp={visits._iso(end)}"
                       f"&selfHost=dev.example.pages.dev{'&' + qs if qs else ''}")[1]


# 这一个小时里：a(1.1.1.1 /)、ipad(2.2.2.2 /)、b2(1.1.1.1 /books)、w1(4.4.4.4 /)、w2(4.4.4.4 /quotes)、安卓(5.5.5.5 /)、us(6.6.6.6 /)
# 共 7 次浏览、5 个会话；自动化浏览器那次不算
ov = stats("overview")
m = {x["key"]: x for x in ov["metrics"]}
ok(m["pageviews"]["value"] == 7 and m["visitors"]["value"] == 5 and m["visits"]["value"] == 5, f"overview counts: {m}")
ok(m["bounce"]["value"] == 60 and m["duration"]["value"] == 36, f"bounce 3/5, avg duration (42+30)/2: {m['bounce']}, {m['duration']}")
ok(m["pageviews"]["change"] == 100 and ov["granularity"] == "hourly" and len(ov["chart"]) == 1 and ov["chart"][0]["pv"] == 7,
   f"vs previous hour (none -> +100%), hourly chart: {m['pageviews']}, {ov['chart']}")
m2 = {x["key"]: x for x in stats("overview", start=t0 + 3600, end=t0 + 7199)["metrics"]}
ok(m2["pageviews"]["value"] == 0 and m2["pageviews"]["change"] == -100, f"next hour vs this one: {m2['pageviews']}")
ov_day = stats("overview", start=t0 - 86400, end=t0 + 3599)
ok(ov_day["granularity"] == "daily" and [c["pv"] for c in ov_day["chart"]] == [1, 7], f"daily chart: {ov_day['chart']}")
ok({x["key"]: x["value"] for x in stats("overview", js=1)["metrics"]}["pageviews"] == 5, "js=1: only visits the page script reported")

pages = stats("pages")
ok(pages[0]["path"] == "/" and pages[0]["views"] == 5 and pages[0]["title"] == "示例的世界" and pages[0]["pct"] == 71, f"pages: {pages}")
ok(stats("pages", countMode="uv")[0]["views"] == 5, "pages by visitors")
ok([r["path"] for r in stats("entry")] == ["/"] and sorted(r["path"] for r in stats("exit")) == ["/", "/books", "/quotes"], "entry / exit pages")
ok(stats("domains") == [{"name": "example.org", "views": 1, "pct": 33}, {"name": "weibo.com", "views": 1, "pct": 33},
                        {"name": "www.google.com", "views": 1, "pct": 33}], f"domains: {stats('domains')}")
ch = {r["name"]: r["views"] for r in stats("channels")}
ok(ch == {"Direct": 4, "Organic": 1, "Referral": 1, "Internal": 1}, f"channels: {ch}")
ok(stats("channel_detail", expandName="Referral") == [{"name": "weibo.com", "views": 1}], "referral detail")
ok(stats("domain_detail", expandName="www.google.com") == [{"name": "www.google.com/search", "views": 1}], "domain detail")
ok({r["name"]: r["views"] for r in stats("devices")} == {"mobile": 3, "desktop": 3, "tablet": 1}, f"devices: {stats('devices')}")
ok(stats("device_models", expandName="mobile")[0] == {"name": "iPhone", "views": 2}, "device models")
ok({r["name"] for r in stats("env_system", subDimension="browsers")} == {"Safari", "Chrome", "Edge"}, "browsers")
ok(stats("browser_versions", expandName="Chrome") == [{"name": "129", "views": 3}], "browser versions")
ok(any(r["name"] == "Windows 10.0 · Chrome 129" for r in stats("env_system", subDimension="os_browser")), "os + browser")
loc = {r["name"]: (r["pv"], r["uv"]) for r in stats("locations")}
ok(loc == {"CN": (6, 4), "US": (1, 1)}, f"locations: {loc}")
cities = stats("location_cities", expandName="CN")
ok({r["name"]: r["views"] for r in cities} == {"Shanghai/Shanghai": 4, "Beijing/Beijing": 2} and cities[0]["tip"] == "31.2, 121.4",
   f"cities: {cities}")
ok({r["name"] for r in stats("location_cities", expandName="CN", subDimension="isp")} == {"China Telecom", "China Unicom"}, "isp")
both = stats("location_cities", expandName="CN", subDimension="both")
ok(both[0]["city"] == "Shanghai/Shanghai" and both[0]["isp"] == "China Telecom" and both[0]["tip"] == "AS4134", f"city+isp: {both[0]}")
ok(stats("languages")[0]["name"] == "zh-CN" and {r["name"] for r in stats("timezones")} == {"Asia/Shanghai", "America/New_York"}, "languages, timezones")
ok(stats("utm") == [{"name": "wechat", "views": 1}], "utm sources")

# 热力图：浏览器在北京时间（getTimezoneOffset = -480）看本周（周日起）；这一小时的 7 次在周一 9 点，前一天那次在周日 9 点
grid = stats("heatmap", tzOffset=-480)
ok(len(grid) == 7 and grid[1][9] == 7 and grid[0][9] == 1 and sum(map(sum, grid)) == 8, f"heatmap local week: {grid[0][9]}, {grid[1][9]}")
ok(stats("heatmap", tzOffset=0)[1][1] == 7, "heatmap in UTC: Monday 01:00")

sess = stats("sessions")
ok(sess["total"] == 5 and sess["page"] == 1 and len(sess["sessions"]) == 5, f"sessions: {sess['total']}")
s4 = next(s for s in sess["sessions"] if s["page_count"] == 2 and s["referrer"] == "weibo.com/u/1")
ok([t["path"] for t in s4["trail"]] == ["/", "/quotes"] and s4["browser"] == "Chrome" and s4["os"] == "Windows"
   and s4["first_seen"].endswith("Z"), f"session trail: {s4}")
sk = stats("sankey")
flows = {(l["from"], l["to"]): l["flow"] for l in sk["links"]}
ok(flows[("s0:/", "s1:/books")] == 1 and flows[("s0:/", "s1:/quotes")] == 1 and flows[("s0:/", "_exit")] == 3, f"sankey: {flows}")

api.now = lambda: clock[0]
st = call("GET", "/v1/status", token="tok")[1]
ok(st["visits"] == {"dev.example.pages.dev": {"total": 8, "last_24h": 7}, "example.org": {"total": 1, "last_24h": 1}},
   f"status counts visits per site, without bots: {st['visits']}")
ok({x["key"]: x["value"] for x in call("GET", f"/v1/admin/stats?metric=overview&startTimestamp={visits._iso(t0)}&endTimestamp={visits._iso(t0 + 3599)}&selfHost=example.org")[1]["metrics"]}["pageviews"] == 1,
   "the production site sees only its own visit")
ok(call("GET", f"/v1/admin/stats?metric=pages&startTimestamp={visits._iso(t0)}&endTimestamp={visits._iso(t0 + 3599)}")[0] == 400, "no selfHost -> 400")
rg = stats("range")
ok(rg["minTs"] == visits._iso((t0 - 86400 + 300) // 3600 * 3600) and rg["maxTs"].endswith(":59:59.999Z"), f"range: {rg}")
ok(call("GET", "/v1/admin/stats?metric=nope&startTimestamp=2026-10-19T00:00:00Z&endTimestamp=2026-10-19T01:00:00Z")[0] == 400, "unknown metric -> 400")
ok(call("GET", "/v1/admin/stats?metric=pages&startTimestamp=x&endTimestamp=y")[0] == 400, "bad time -> 400")
ok(call("GET", "/v1/admin/nope")[0] == 404, "unknown admin path -> 404")

# 预览站有自己的库：预览站的令牌读写预览库，正式站的库里看不到；没配预览库就拒绝，不退回去用别的库
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\nINFLUENCIAL_PREVIEW_API_TOKEN=ptok\nINFLUENCIAL_PREVIEW_ADMIN_TOKEN=padm\n" + HANDLE)
prod_n = lambda: sconn.execute("SELECT COUNT(*) AS n FROM visits").fetchone()["n"]
n0 = prod_n()
ok(call("POST", "/v1/admin/visits", {"id": str(uuid.uuid4()), "host": "dev.example.pages.dev", "path": "/"}, token="padm")[0] == 503
   and prod_n() == n0, "preview token without a preview db -> 503, nothing written to prod")
ok(call("GET", "/v1/status", token="ptok")[0] == 503 and call("GET", "/v1/zhihu/contents?limit=1", token="ptok")[0] == 200,
   "without a site db: status 503, content still readable")
PREVIEW = env.extra_schema("PREVIEW_")
SECRETS.write_text(SECRETS.read_text() + PREVIEW)
ok(call("POST", "/v1/admin/visits", {"id": str(uuid.uuid4()), "host": "x", "path": "/"}, token="ptok")[0] == 401
   and call("GET", "/v1/status", token="padm")[0] == 401, "read and admin tokens are not interchangeable on preview either")
pv = str(uuid.uuid4())
s_, _ = call("POST", "/v1/admin/visits", {"id": pv, "host": "dev.example.pages.dev", "path": "/", "ip": "1.1.1.1", "ua": IPHONE}, token="padm")
pconn = store.connect_site("preview")
ok(s_ == 200 and prod_n() == n0 and pconn.execute("SELECT COUNT(*) AS n FROM visits WHERE id = %s", (pv,)).fetchone()["n"] == 1,
   "preview visit goes to the preview db only")
ok(call("PUT", f"/v1/admin/visits/{pv}", {"s": 390}, token="padm")[1] == {"matched": True}
   and call("PUT", f"/v1/admin/visits/{pv}", {"s": 390})[1] == {"matched": False}, "enrich finds it via the preview token only")
store.set_status(conn, "zhihu", "ok", "列表 1 条", items=1)
st_p = call("GET", "/v1/status", token="ptok")[1]
ok(st_p["visits"] == {"dev.example.pages.dev": {"total": 1, "last_24h": 1}} and st_p["zhihu"]["total"] == 0
   and st_p["jobs"]["zhihu"]["items"] == 1, f"preview status: visits from the preview db, jobs from the data source: {st_p['visits']}")
ok(call("GET", "/v1/status", token="tok")[1]["visits"]["dev.example.pages.dev"]["total"] == 8, "prod status unchanged")

# ---- 展示统计（首页每次选中展示一个项目记一次；点击进详情 = 访问统计里那一页的访问） ----
H = "dev.example.pages.dev"
clock[0] = int(datetime(2026, 10, 20, 1, 0, tzinfo=timezone.utc).timestamp())
t0 = clock[0]
v1 = visit("/", ip="7.7.7.1", ua=WIN, host=H)
v2 = visit("/", ip="7.7.7.2", ua=IPHONE, host=H)
vbot = visit("/", ip="7.7.7.3", ua=ANDROID, host=H)
call("PUT", f"/v1/admin/visits/{vbot}", {"b": 200})            # 脚本认出的自动化浏览器
other = visit("/", ip="7.7.7.4", ua=WIN, host="other.example")
ITEM = lambda k, i, label="", href="": {"kind": k, "id": i, "label": label or i, "href": href}
imp = lambda vid, items, via="load", host=H: call("POST", "/v1/admin/impressions", {"visit_id": vid, "host": host, "via": via, "items": items})
A = ITEM("wechat", "w1", "公众号一篇", "/to/wechat/article/MzA%3D%3D~1~1~" + "a" * 32)
B = ITEM("flickr", "5000", "一张照片", "/photo/5000")
ok(imp(v1, [A, B]) == (200, {"recorded": 2}) and imp(v2, [A]) == (200, {"recorded": 1}), "impressions recorded")
ok(imp(v1, [B], via="refresh") == (200, {"recorded": 1}), "a refresh adds to the original visit")
imp(vbot, [A, B])
imp(other, [A], host="other.example")
imp(str(uuid.uuid4()), [A])                                     # 访问不存在（比如伪造的编号）：不算
ok(call("POST", "/v1/admin/impressions", {"visit_id": v1, "items": [A]}, token="tok")[0] in (401, 403), "read token can't record")
bad = lambda b: call("POST", "/v1/admin/impressions", b)
ok(bad({"visit_id": "x", "items": [A]})[0] == 400 and bad({"visit_id": v1, "items": []})[0] == 400 and bad({"visit_id": v1, "items": "a"})[0] == 400
   and bad({"visit_id": v1, "items": [{"kind": "Bad Kind", "id": "1"}]})[0] == 400 and bad({"visit_id": v1, "items": [{"kind": "ok", "id": ""}]})[0] == 400
   and bad({"visit_id": v1, "via": "x", "items": [A]})[0] == 400 and bad({"visit_id": v1, "items": [ITEM("k", str(i)) for i in range(101)]})[0] == 400,
   "bad visit id, empty / too many / badly shaped items, bad via -> 400")
# 点击：有人点进了 A 的详情（来自首页）、有人直接打开、爬虫也打开了一次；B 没人点
visit(A["href"], ip="7.7.7.1", ua=WIN, host=H, ref="https://" + H + "/")
visit(A["href"], ip="7.7.7.9", ua=WIN, host=H)
vb = visit(A["href"], ip="7.7.7.8", ua=ANDROID, host=H)
call("PUT", f"/v1/admin/visits/{vb}", {"b": 200})
clock[0] = t0 + 3600
q = f"?selfHost={H}&startTimestamp={visits._iso(t0 - 60)}&endTimestamp={visits._iso(t0 + 7200)}"
s_, st = call("GET", "/v1/admin/impressions" + q)
by = {i["id"]: i for i in st["items"]}
ok(s_ == 200 and set(by) == {"w1", "5000"} and by["w1"]["impressions"] == 2 and by["5000"]["impressions"] == 2, f"bots, other hosts and unknown visits are not counted: {by}")
ok(by["5000"]["refreshed"] == 1 and by["w1"]["refreshed"] == 0 and by["w1"]["sessions"] == 2 and by["5000"]["sessions"] == 1, "refresh share and distinct sessions")
ok(by["w1"]["visits"] == 2 and by["w1"]["from_home"] == 1 and by["5000"]["visits"] == 0 and by["w1"]["label"] == "公众号一篇" and by["w1"]["href"] == A["href"],
   "clicks = visits to the href (bots excluded), from_home = those that came from the home page")
ok(st["total"] == 4 and [i["impressions"] for i in st["items"]] == [2, 2], "total, and sorted by impressions")
ok(call("GET", "/v1/admin/impressions" + q, token="tok")[0] in (401, 403), "read token can't read the numbers")
s_, st2 = call("GET", f"/v1/admin/impressions?selfHost={H}&startTimestamp={visits._iso(t0 + 4000)}&endTimestamp={visits._iso(t0 + 5000)}")
ok(s_ == 200 and st2["items"] == [] and st2["total"] == 0, "range outside the data -> nothing")
ok(call("GET", f"/v1/admin/impressions?selfHost={H}&startTimestamp=garbage")[0] == 400, "bad timestamp -> 400")
ok(call("GET", f"/v1/admin/impressions?selfHost=other.example&startTimestamp={visits._iso(t0 - 60)}&endTimestamp={visits._iso(t0 + 7200)}")[1]["total"] == 1, "the other host is counted separately")

pconn.close()
sconn.close()
srv.shutdown()
conn.close()
env.finish()
