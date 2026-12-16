"""用假的豆瓣接口测 douban.run 的几种情况和 API 的两个豆瓣接口，不联网（数据库用 PG 测试库）。用法：python3 be/test/test_douban.py"""

import json, os, sys, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
json.dump(config, open(common.CONFIG_FILE, "w"))
import itertools
import api, douban, store
douban.PAUSE = 0
# 几轮在同一秒里就跑完了，下架判断靠时间先后，给一个每次都往前走的时钟。
douban.now = itertools.count(1_800_000_000, 10).__next__

def jpeg(w, h):
    # 够 douban.jpeg_size 认的最小 JPEG 头：SOI、一段 APP0、SOF0（帧头里有高和宽）。
    return (b"\xff\xd8" + b"\xff\xe0\x00\x04xx" + b"\xff\xc0\x00\x11\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big")
            + b"\x03" + b"\x00" * 9 + b"tail")


JPEG = jpeg(540, 783)


def subject(i, cover=True):
    return {"id": 1000 + i, "title": f"书{i}", "year": str(2025 - i), "subtype": "book", "rating_num": 8.0,
            "url": f"https://book.douban.com/subject/{1000 + i}/",
            "cover_url": f"https://img2.doubanio.com/view/subject/m/public/s{900 + i}.jpg" if cover else ""}


works = [subject(0), subject(1), subject(2)]   # 人物页上实际有的全部作品
total = None          # None：照实报 len(works)
collection_ids = []   # 「按收藏数」那份给哪几部
hot_ids = []          # 「按热度」那份（基本信息接口）给哪几部
broken = {}           # 封面文件名 → 要抛的错（或要返回的非 JPEG 内容）
broken_detail = set() # 详细信息取不到的条目号
calls = []
cookie_calls = []     # 带了 cookie 的请求：(地址, cookie)
login_ok = True       # 「全部作品」网页认不认登录
others = 0            # 「全部作品」网页上不是书的作品有几部（排在书后面）
titles = {}           # 图片号 → 详情页上完整的标题（没有这一项的详情页没有说明那一块）
gallery = []          # 人物图库里的图（默认空，图库的测试再填）：[(图片号, 说明, (宽, 高))]
gallery_down = [False]
photo_calls = []


def creation_li(s):
    return (f'<li class="creation"><a href="{s["url"]}" class="cover"><img src="{s["cover_url"].replace("/m/", "/l/")}" alt="x" /></a>'
            f'<div class="meta"><h6><a href="{s["url"]}" target="_blank">{s["title"]}</a> <span>({s["year"]})</span>'
            f'<span> [ 译者 / 校注 ] </span></h6><div class="roles"><div>作者：某甲</div></div></div></li>')


def creations_page(url):
    start = int(url.split("start=")[1].split("&")[0])
    books = sorted(works, key=lambda s: -int(s["year"]))
    items = [creation_li(s) for s in books] + [
        f'<li class="creation"><a href="https://movie.douban.com/subject/{9000 + i}/" class="cover"></a><h6><a href="#">片{i}</a></h6></li>'
        for i in range(others)]
    n = (len(works) if total is None else total) + others
    return (f"<html><head><title>站长 Site Owner的全部作品 ({n})</title></head><body><ul class=\"creations\">"
            + "".join(items[start:start + 10]) + "</ul></body></html>").encode()


def gallery_page(url):
    start = int(url.split("start=")[1].split("&")[0])
    lis = "".join(f'<li data-id="{i}"> <a href="/personage/10000001/photo/{i}" target="_blank"><img src="https://img3.doubanio.com/view/photo/photo/public/p{i}.jpg"></a>'
                  f' <div class="size">{w}x{h}</div> <div class="name">{cap}</div> </li>' for i, cap, (w, h) in gallery[start:start + 4])
    return f'<html><head><title>站长的图片</title></head><body><ul class="pics">{lis}</ul></body></html>'.encode()


def photo_page(url):
    pid = url.rstrip("/").rsplit("/", 1)[-1]
    if pid in titles:
        return (f'<html><body><img src="https://img3.doubanio.com/view/photo/l/public/p{pid}.jpg"> <div class="photo_descri"> '
                f'<div class="edtext pl">{titles[pid]}</div> </div></body></html>').encode()
    if pid == "2099":
        return b"<html><body>sec.douban.com</body></html>"
    return f'<html><body><img src="https://img3.doubanio.com/view/photo/l/public/p{pid}.jpg"></body></html>'.encode()


def fake_get(url, referer=None, limit=1 << 20, cookies=None):
    if "/photo/" in url and "/view/photo/" not in url and "/photos/" not in url:
        photo_calls.append((url, referer, bool(cookies)))
        if gallery_down[0]:
            raise douban.FetchError(f"HTTP 500：{url}")
        return photo_page(url)
    if "/photos/" in url:
        photo_calls.append((url, referer, bool(cookies)))
        if gallery_down[0]:
            raise douban.FetchError(f"HTTP 500：{url}")
        return gallery_page(url)
    if "/view/photo/" in url:
        photo_calls.append((url, referer, bool(cookies)))
        size = url.split("/view/photo/")[1].split("/")[0]
        return jpeg(1619, 1080) if size == "l" else jpeg(540, 360)
    calls.append((url, referer))
    if cookies:
        cookie_calls.append((url, dict(cookies)))
    n = len(works) if total is None else total
    if "/creations?" in url:
        if not login_ok:
            raise douban.NoCreations("豆瓣把请求转去了 sec.douban.com，多半是没登录上")
        return creations_page(url)
    if "/j/personage/" in url:
        if "sortby=time" in url:
            items = sorted(works, key=lambda s: -int(s["year"]))[:10]
        else:
            items = [s for s in works if s["id"] in collection_ids][:10]
        return json.dumps({"r": 0, "data": {"items": [{"subject": s} for s in items], "total": n}}).encode()
    if "/rexxar/api/v2/book/" in url:
        bid = url.rsplit("/", 1)[-1]
        if bid in broken_detail:
            raise douban.FetchError(f"HTTP 500：{url}")
        return json.dumps({"title": f"书{bid}", "subtitle": [f"副{bid}"], "author": ["某甲", ""], "translator": ["站长"],
                           "press": ["甲社", "乙社"], "pubdate": ["2021-11"], "pages": ["390"], "intro": "简介\n第二段",
                           "rating": {"value": 9.1}}).encode()
    if "/rexxar/" in url:
        # 基本信息接口的形状：条目号是字符串，年份在 extra 里，封面在 cover.normal 里，带角色。
        hot = [{"roles": ["译者"], "subject": {"id": str(s["id"]), "title": s["title"], "url": s["url"],
                                               "extra": {"year": s["year"]}, "cover": {"normal": {"url": s["cover_url"]}}}}
               for s in works if s["id"] in hot_ids][:10]
        return json.dumps({"modules": [{"type": "user_collection", "payload": {}},
                                       {"type": "work_collections", "payload": {"collections": [
                                           {"title": "图书", "total": n, "works": hot}]}}]}).encode()
    f = url.rsplit("/", 1)[-1]
    if f in broken:
        if isinstance(broken[f], bytes):
            return broken[f]
        raise douban.FetchError(broken[f])
    return jpeg(540, 540) + f.encode() if f == "s7777.jpg" else JPEG + f.encode()


real_get = douban._get
douban._get = fake_get
conn = store.connect(init=True)
def status(): return store.job_statuses(conn)["douban"]
def covers(): return [c for c in calls if "doubanio" in c[0]]
def details(): return [c for c in calls if "/rexxar/api/v2/book/" in c[0]]

# 1 正常：作品按顺序存下，封面带豆瓣的来源页逐张下载
r = douban.run(conn)
rows = conn.execute("SELECT id, position, cover_file, cover_fetched, cover FROM douban_works ORDER BY position").fetchall()
ok(r is None and status()["state"] == "ok" and status()["works"] == 3, f"run ok: r={r} {status()['message']}")
ok([x["id"] for x in rows] == ["1000", "1001", "1002"] and [x["position"] for x in rows] == [0, 1, 2], "ids and positions")
ok(all(x["cover_fetched"] == x["cover_file"] and bytes(x["cover"]).startswith(b"\xff\xd8") for x in rows), "covers stored")
ok(douban.jpeg_size(JPEG) == (540, 783) and douban.jpeg_size(b"<html>") is None and douban.jpeg_size(b"\xff\xd8\xff") is None, "jpeg_size")
sizes = conn.execute("SELECT cover_width, cover_height FROM douban_works ORDER BY position").fetchall()
ok(all((s["cover_width"], s["cover_height"]) == (540, 783) for s in sizes), f"cover sizes stored: {sizes}")
ok(len(covers()) == 3 and all(ref == "https://book.douban.com/" for _, ref in covers())
   and all("/view/subject/m/public/" in u for u, _ in covers()), f"cover requests: {covers()}")
ok("personage/10000001/" in calls[0][0], f"personage from config: {calls[0][0]}")
ok(len(details()) == 3 and all(ref == "https://m.douban.com/" for _, ref in details()), f"details fetched with m.douban.com referer: {details()}")
d0 = conn.execute("SELECT detail FROM douban_works WHERE id = '1000'").fetchone()["detail"]
ok(d0["translator"] == ["站长"] and d0["press"] == ["甲社", "乙社"] and "rating" not in d0 and "title" not in d0,
   f"only the detail keys are stored: {sorted(d0)}")
ok([c for c in calls if "/rexxar/" in c[0]][0][1] == "https://www.douban.com/personage/10000001/", "rexxar asked with the personage page as referer")

# 尺寸没记的老封面：启动时从存着的 JPEG 补算，不重下
conn.execute("UPDATE douban_works SET cover_width = NULL, cover_height = NULL WHERE id = '1000'"); conn.commit()
calls.clear()
douban.fill_sizes(conn)
ok(conn.execute("SELECT cover_width FROM douban_works WHERE id = '1000'").fetchone()["cover_width"] == 540 and not calls,
   "missing size backfilled from stored cover, nothing downloaded")

# 2 再跑一轮：没变的封面不重下
calls.clear()
r = douban.run(conn)
ok(r is None and len(covers()) == 0 and len(calls) == 3, f"second run: three lists, no cover or detail downloads ({calls})")

# 详细信息上次取过已满一个常规间隔：重取
douban.every = lambda: 0
calls.clear()
douban.run(conn)
ok(len(details()) == 3, f"stale details refetched: {len(details())}")
douban.every = lambda: douban.cfg(douban.JOB, "every_seconds")

# 3 豆瓣换了一本的封面：只重下那一张
works[1] = {**works[1], "cover_url": "https://img9.doubanio.com/view/subject/m/public/s7777.jpg"}
calls.clear()
douban.run(conn)
ok([u.rsplit("/", 1)[-1] for u, _ in covers()] == ["s7777.jpg"], f"changed cover refetched: {covers()}")

# 4 一部作品不在人物页上了；新增一部没有封面的
works = [works[0], works[1], subject(3, cover=False)]
r = douban.run(conn)
ok(r is None and status()["covers_missing"] == 0, f"no cover is not missing: r={r} {status()}")

# 5 三份合起来凑不齐总数：拿到的照存，但不算取过全量（没凑到的不当成下架），报错，按常规间隔再来
total = 5
before = store.kv_get(conn, "douban:last_full_list_at")
r = douban.run(conn)
ok(r is None and status()["state"] == "error" and "只凑到 3/5" in status()["message"], f"incomplete: r={r} {status()['message']}")
ok(store.kv_get(conn, "douban:last_full_list_at") == before, "incomplete: full-list time unchanged")
total = None

# 6 封面下载失败、下回来的不是 JPEG：其余照常，过一会儿重试
works = works + [subject(4), subject(5)]
broken = {"s904.jpg": "HTTP 418：x", "s905.jpg": b"<html>"}
r = douban.run(conn)
ok(r == douban.RETRY and status()["state"] == "ok" and status()["covers_missing"] == 2 and "2 张封面没下成" in status()["message"],
   f"cover failures: r={r} {status()['message']}")

# 7 一部的详细信息取不到：其余照常，过一会儿重试；重试那轮只取缺的那部（上面两张封面还是坏的，照样在重试）
works = works + [subject(6)]
broken_detail = {"1006"}
calls.clear()
r = douban.run(conn)
ok(r == douban.RETRY and status()["details_missing"] == 1 and "1 部的详细信息没取到" in status()["message"],
   f"detail failure: r={r} {status()['message']}")
broken_detail = set()
calls.clear()
r = douban.run(conn)
ok(status()["details_missing"] == 0 and [u.rsplit("/", 1)[-1] for u, _ in details()] == ["1006"], f"retry fetches only the missing detail: {details()}")
works = works[:-1]
douban.run(conn)

# API
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
os.makedirs(env.data / "secrets", exist_ok=True)
HANDLE = env.extra_schema("PROD_") + env.source_readonly()
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\n" + HANDLE)


def get(path, token="tok"):
    h = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, headers=h), timeout=10) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


s, body, h = get("/v1/douban/works")
items = json.loads(body)["items"]
ok(s == 200 and [i["id"] for i in items] == ["1000", "1001", "1003", "1004", "1005"], f"works: gone one excluded, in order: {[i['id'] for i in items]}")
ok(set(items[0]) == {"id", "title", "year", "url", "cover", "cover_width", "cover_height", "featured", "showcase", "subtitle", "authors",
                     "translators", "press", "pubdate", "pages", "intro"} and items[0]["year"] == "2025", f"work fields: {items[0]}")
ok(items[0]["authors"] == ["某甲"] and items[0]["translators"] == ["站长"] and items[0]["press"] == "甲社 / 乙社"
   and items[0]["subtitle"] == "副1000" and items[0]["pubdate"] == "2021-11" and items[0]["pages"] == "390"
   and items[0]["intro"] == "简介\n第二段", f"detail fields flattened: {items[0]}")
ok(not any(i["featured"] for i in items), "no featured work when douban.featured is empty")
config["douban"]["featured"] = ["1001", "1004", "9999"]
json.dump(config, open(common.CONFIG_FILE, "w"))
items = json.loads(get("/v1/douban/works")[1])["items"]
ok([i["id"] for i in items if i["featured"]] == ["1001", "1004"], "featured flags follow the list in config.json")
config["douban"]["featured"] = "1003"
json.dump(config, open(common.CONFIG_FILE, "w"))
items = json.loads(get("/v1/douban/works")[1])["items"]
ok([i["id"] for i in items if i["featured"]] == ["1003"], "a single id as a string also works")

# 后台写精选：只认 INFLUENCIAL_ADMIN_TOKEN；保存过以后以后台的为准，空列表就是不要
def put(path, body, token="adm"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers=h, method="PUT"), timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

ok(put("/v1/admin/featured", {"ids": ["1001"]})[0] == 503, "no admin token configured -> 503 (never open)")
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + HANDLE)
ok(put("/v1/admin/featured", {"ids": ["1001"]}, token="tok")[0] == 401, "read token cannot write")
ok(put("/v1/admin/featured", {"ids": ["1001"]}, token=None)[0] == 401, "no token -> 401")
ok(get("/v1/admin/featured", token="tok")[0] == 401, "read token cannot touch /v1/admin/")
ok(put("/v1/admin/featured", {"ids": "1001"})[0] == 400 and put("/v1/admin/featured", b"[1]")[0] == 400
   and put("/v1/admin/featured", b"{x")[0] == 400, "bad bodies -> 400")
s_, body_ = put("/v1/admin/featured", {"ids": ["1001", "9999"]})
ok(s_ == 400 and body_["error"] == "unknown_work", f"unknown work -> 400: {body_}")
ok(put("/v1/admin/nope", {"ids": []})[0] == 404, "unknown admin path -> 404")
s_, body_ = put("/v1/admin/featured", {"ids": ["1004", "1000", "1004"]})
items = json.loads(get("/v1/douban/works")[1])["items"]
ok(s_ == 200 and body_ == {"featured": ["1004", "1000"]} and [i["id"] for i in items if i["featured"]] == ["1000", "1004"],
   f"saved featured wins over config.json: {body_}")
put("/v1/admin/featured", {"ids": []})
items = json.loads(get("/v1/douban/works")[1])["items"]
ok(not any(i["featured"] for i in items), "saved empty list -> no featured work, config default ignored")
ok([i["cover"] for i in items] == ["s900.jpg", "s7777.jpg", None, None, None], f"cover only when fetched: {[i['cover'] for i in items]}")
ok([(i["cover_width"], i["cover_height"]) for i in items] == [(540, 783), (540, 540), (None, None), (None, None), (None, None)],
   f"cover sizes: {[(i['cover_width'], i['cover_height']) for i in items]}")
ok(get("/v1/douban/works", token=None)[0] == 401, "works needs token")

# 预览站有自己的库：精选各存各的、互不影响；作品和封面都从数据源库来；预览库没配就 503
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\nINFLUENCIAL_PREVIEW_API_TOKEN=ptok\nINFLUENCIAL_PREVIEW_ADMIN_TOKEN=padm\n" + HANDLE)
ok(get("/v1/douban/works", token="ptok")[0] == 503 and put("/v1/admin/featured", {"ids": ["1004"]}, token="padm")[0] == 503
   and get("/v1/douban/covers/1001/s7777.jpg", token="ptok")[0] == 200, "preview db not configured -> works/featured 503, covers fine")
SECRETS.write_text(SECRETS.read_text() + env.extra_schema("PREVIEW_"))
put("/v1/admin/featured", {"ids": ["1001"]})
ok(put("/v1/admin/featured", {"ids": ["1004"]}, token="ptok")[0] == 401, "preview read token cannot write")
ok(put("/v1/admin/featured", {"ids": ["9999"]}, token="padm")[1]["error"] == "unknown_work", "preview checks works in the data source")
ok([i["id"] for i in json.loads(get("/v1/douban/works", token="ptok")[1])["items"] if i["featured"]] == ["1003"],
   "preview has not saved yet -> config.json default, not prod's saved one")
ok(put("/v1/admin/featured", {"ids": ["1004"]}, token="padm") == (200, {"featured": ["1004"]}), "preview saves its own featured")
with store.connect_site("prod") as sconn:
    prod_saved = store.kv_get(sconn, "douban:featured")
ok([i["id"] for i in json.loads(get("/v1/douban/works", token="ptok")[1])["items"] if i["featured"]] == ["1004"]
   and [i["id"] for i in json.loads(get("/v1/douban/works")[1])["items"] if i["featured"]] == ["1001"]
   and prod_saved == '["1001"]' and store.kv_get(conn, "douban:featured") is None,
   "each site sees its own featured; nothing written to the data source")
ok(json.loads(get("/v1/douban/works", token="ptok")[1]) == {"items": [dict(i, featured=i["id"] == "1004") for i in
   json.loads(get("/v1/douban/works")[1])["items"]]}, "preview works = prod works, only featured differs")
ok(get("/v1/douban/covers/1001/s7777.jpg", token="ptok")[1] == get("/v1/douban/covers/1001/s7777.jpg")[1], "same covers")
SECRETS.write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + HANDLE)
put("/v1/admin/featured", {"ids": []})

s, body, h = get("/v1/douban/covers/1001/s7777.jpg")
ok(s == 200 and h["Content-Type"] == "image/jpeg" and body == jpeg(540, 540) + b"s7777.jpg", f"cover bytes: {s} {h['Content-Type']}")
ok(get("/v1/douban/covers/1001/s901.jpg")[0] == 404, "old cover file name -> 404")
ok(get("/v1/douban/covers/1004/s904.jpg")[0] == 404, "cover not fetched -> 404")
ok(get("/v1/douban/covers/1001/s7777.jpg", token=None)[0] == 401, "cover needs token")
st = json.loads(get("/v1/status")[1])
ok(st["douban"] == {"works": 5, "covers": 2}, f"status: {st['douban']}")

# 8 凑不齐的一轮：没见到的作品照旧在显示，详细信息照样补；有详细信息没取到，凑不齐也一小时后重试
broken = {}
works = works + [subject(7)]
broken_detail = {"1007"}
douban.run(conn)
works = works[:-1]
total = len(works) + 1
r = douban.run(conn)
ok(r == douban.RETRY and status()["state"] == "error" and status()["covers_missing"] == 0 and status()["details_missing"] == 1,
   f"incomplete + missing detail -> retry: r={r} {status()['message']}")
broken_detail = set()
calls.clear()
r = douban.run(conn)
ok(r is None and [u.rsplit("/", 1)[-1] for u, _ in details()] == ["1007"],
   f"unseen-but-shown work gets its detail in an incomplete round: r={r} {details()}")
total = None

# 连不上时停一下再试一次；HTTP 错误不重试
real_urlopen, opened = douban.urllib.request.urlopen, []
def flaky(req, timeout):
    opened.append(req.full_url)
    if len(opened) == 1:
        raise douban.urllib.error.URLError("handshake timed out")
    raise douban.urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
douban.urllib.request.urlopen, douban.RECONNECT_PAUSE = flaky, 0
try:
    real_get("https://example.invalid/x")
except douban.FetchError as e:
    err = str(e)
ok(len(opened) == 2 and err.startswith("HTTP 404"), f"reconnect once, then HTTP error not retried: {opened} {err}")
opened.clear()
douban.urllib.request.urlopen = lambda req, timeout: (opened.append(1), (_ for _ in ()).throw(TimeoutError("t")))[1]
try:
    real_get("https://example.invalid/y")
except douban.FetchError as e:
    err = str(e)
ok(len(opened) == 2 and err.startswith("连不上"), f"two connection failures -> FetchError: {err}")
douban.urllib.request.urlopen = real_urlopen

# 合并：时间那份只给前 10，最老的两部只在热度那份里（年份、封面从那份来）；同一部在几份里出现只算一次
works = [subject(i) for i in range(12)]
collection_ids = [1003, 1011]
hot_ids = [1000, 1010, 1011]
calls.clear()
merged, n = douban.fetch_top_lists("10000001")
ok(n == 12 and [str(w["id"]) for w in merged] == [str(1000 + i) for i in range(12)],
   f"merged 12 in year order: {[w['id'] for w in merged]}")
ok(merged[10]["year"] == "2015" and merged[11]["year"] == "2014" and douban.cover_file(merged[11]) == "s911.jpg",
   f"hot-only works get year and cover: {merged[10:]}")
ok(merged[0].get("roles") == ["译者"] and merged[0]["rating_num"] == 8.0 and "roles" not in merged[1],
   "fields from several lists are combined")

# 带登录：翻完「全部作品」网页的两页，12 部都有，不再取三份前 10；条目、年份、封面、角色从网页上认
import creds
creds.set_value("douban-cookie", "1234:secret")
before = int(store.kv_get(conn, "douban:last_full_list_at"))
calls.clear(); cookie_calls.clear()
r = douban.run(conn)
ok(r is None and status()["state"] == "ok" and status()["works"] == 12 and "带登录取的全部作品" in status()["message"],
   f"logged in: all works: r={r} {status()['message']}")
ok([u.split("start=")[1].split("&")[0] for u, _ in cookie_calls] == ["0", "10"]
   and all(c == {"dbcl2": '"1234:secret"'} for _, c in cookie_calls) and not [c for c in calls if "/j/personage/" in c[0] or "elessar" in c[0]],
   f"two creations pages with the cookie, no anonymous lists: {[u for u, _ in calls][:4]}")
ok(all(ref == "https://www.douban.com/personage/10000001/" for u, ref in calls if "/creations?" in u), "creations asked with the personage page as referer")
rows = conn.execute("SELECT id, year, cover_file, raw FROM douban_works WHERE last_seen_at = (SELECT MAX(last_seen_at) FROM douban_works) ORDER BY position").fetchall()
ok([x["id"] for x in rows] == [str(1000 + i) for i in range(12)] and rows[11]["year"] == "2014" and rows[11]["cover_file"] == "s911.jpg"
   and rows[0]["raw"]["roles"] == ["译者", "校注"], f"parsed from the page: {[(x['id'], x['year'], x['cover_file']) for x in rows][-2:]}")
ok(int(store.kv_get(conn, "douban:last_full_list_at")) > before, "complete list counts as a full list")

# 页上还有不是书的作品：翻完了就不算进总数，照样是全的
others = 3
calls.clear()
r = douban.run(conn)
ok(r is None and status()["state"] == "ok" and status()["works"] == 12, f"non-book works don't make it incomplete: {status()['message']}")
others = 0

# 登录没过：退回三份前 10（这里三份合起来正好凑齐 12 部），状态里写明
login_ok = False
calls.clear()
r = douban.run(conn)
ok(status()["works"] == 12 and "带登录取全部作品没成" in status()["message"] and "sec.douban.com" in status()["message"]
   and [c for c in calls if "/j/personage/" in c[0]], f"login failed -> fall back to the top lists: {status()['message']}")
ok("secret" not in status()["message"], "cookie value not in status")
login_ok = True

# 网页认不出来（没有「全部作品 (N)」）也退回
try:
    douban.parse_creations("<html><title>登录豆瓣</title></html>"); err = None
except douban.NoCreations as e:
    err = str(e)
ok(err and "认不出来" in err, f"unrecognised page -> NoCreations: {err}")
# 书名里的转义字符、没有年份、没有角色
w, n, t = douban.parse_creations('<title>某人的全部作品 (1)</title><li class="creation"><a href="https://book.douban.com/subject/42/" class="cover">'
                                 '<img src="https://img1.doubanio.com/view/subject/l/public/s1.jpg" /></a><div class="meta"><h6>'
                                 '<a href="https://book.douban.com/subject/42/" target="_blank">A &amp; B</a> <span>()</span></h6></div></li>')
ok((n, t) == (1, 1) and w == [{"id": "42", "title": "A & B", "url": "https://book.douban.com/subject/42/", "year": "",
                                "cover_url": "https://img1.doubanio.com/view/subject/l/public/s1.jpg", "roles": []}], f"edge cases parsed: {w}")

# 真的 _get 带 cookie：不跟跳转，被转走就是 NoCreations；响应传到一半断掉的再连一次
import email.message, http.client
class Resp:
    def __init__(self, body, cut=False): self.body, self.cut = body, cut
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self, n):
        if self.cut:
            raise http.client.IncompleteRead(b"half")
        return self.body
class Opener:
    def __init__(self, plan): self.plan, self.headers = plan, []
    def open(self, req, timeout):
        self.headers.append(req.get_header("Cookie"))
        step = self.plan.pop(0)
        if isinstance(step, Exception):
            raise step
        return step
hdr = email.message.Message(); hdr["Location"] = "https://sec.douban.com/c?r=x"
douban._no_redirect = Opener([douban.urllib.error.HTTPError("u", 302, "Found", hdr, None)])
try:
    real_get("https://www.douban.com/personage/1/creations?start=0", cookies={"dbcl2": '"1:a"'}); err = None
except douban.NoCreations as e:
    err = str(e)
ok(err and "sec.douban.com" in err and douban._no_redirect.headers == ['dbcl2="1:a"'], f"redirect -> NoCreations: {err}")
douban._no_redirect = Opener([Resp(b"", cut=True), Resp(b"page")])
ok(real_get("https://www.douban.com/x", cookies={"dbcl2": "x"}) == b"page" and len(douban._no_redirect.headers) == 2, "truncated body retried once")

# ---- 人物图库（所有者给精选配图时从里面选） ----
def jget(path, token="tok"):
    st, data, _ = get(path, token)
    return st, json.loads(data)


gallery[:] = [(str(2000 + i), f"图{i}的说明", (5472, 3648)) for i in range(6)]
photo_calls.clear()
r = douban.run(conn)
prows = conn.execute("SELECT id, file, caption, width, height, position, image_width, image_height, image_fetched FROM douban_photos ORDER BY position").fetchall()
ok(r is None and status()["state"] == "ok" and "图库 6 张" in status()["message"], f"gallery fetched: {status()['message']}")
ok([x["id"] for x in prows] == [str(2000 + i) for i in range(6)] and prows[0]["file"] == "p2000.jpg" and prows[0]["caption"] == "图0的说明"
   and (prows[0]["width"], prows[0]["height"]) == (5472, 3648) and (prows[0]["image_width"], prows[0]["image_height"]) == (1619, 1080)
   and all(x["image_fetched"] == x["file"] for x in prows), "photos, captions, sizes stored")
lists = [c for c in photo_calls if "/photos/" in c[0]]
ok([c[0].split("start=")[1].split("&")[0] for c in lists] == ["0", "4", "6"], f"gallery paged until nothing new: {[c[0].split('start=')[1][:2] for c in lists]}")
imgs = [c for c in photo_calls if "/view/photo/" in c[0]]
ok(len(imgs) == 12 and {c[0].split("/view/photo/")[1].split("/")[0] for c in imgs} == {"l", "m"} and all(c[1] == "https://www.douban.com/" for c in imgs), "l and m downloaded with the douban referer")
photo_calls.clear()
douban.run(conn)
ok(not [c for c in photo_calls if "/view/photo/" in c[0]], "second run downloads no photo again")

s_, body = jget("/v1/douban/photos")
ok(s_ == 200 and [i["id"] for i in body["items"]] == [str(2000 + i) for i in range(6)] and body["items"][0] == {"id": "2000", "caption": "", "width": 1619, "height": 1080,
   "original_width": 5472, "original_height": 3648}, f"photo list (the detail page has no title -> empty caption): {body['items'][0]}")
def raw(path, token="tok"):
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"}), timeout=10) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), None
s_, data, ct = raw("/v1/douban/photos/2000")
ok(s_ == 200 and ct == "image/jpeg" and douban.jpeg_size(data) == (1619, 1080), "photo image (l)")
s_, data, ct = raw("/v1/douban/photos/2000/thumb")
ok(s_ == 200 and douban.jpeg_size(data) == (540, 360), "photo thumbnail (m)")
ok(raw("/v1/douban/photos/9999")[0] == 404 and raw("/v1/douban/photos/2000/big")[0] in (404, 400) and raw("/v1/douban/photos/2000", token="bad")[0] == 401, "unknown photo / path / token")

# 完整的标题：列表页上的说明被截断了，详情页上才是所有者填的完整标题；没填的是空串
ok(douban.parse_photo_title('<div class="photo_descri"> <div class="edtext pl">与&amp;<b>A</b>\n 合影</div> </div>') == "与&A 合影"
   and douban.parse_photo_title('<img src="https://img3.doubanio.com/view/photo/l/public/p1.jpg">') == "" and douban.parse_photo_title("<html>验证</html>") is None, "parse_photo_title")
titles.update({"2000": "与某位作者合影", "2002": "与另一位作者合影"})
photo_calls.clear()
douban.run(conn)
detail_calls = [c for c in photo_calls if "/photo/" in c[0] and "/view/photo/" not in c[0] and "/photos/" not in c[0]]
ok(len(detail_calls) == 6 and detail_calls[0][0] == "https://www.douban.com/personage/10000001/photo/2000/" and detail_calls[0][1] == "https://www.douban.com/personage/10000001/",
   f"a detail page per photo, every run: {[c[0][-12:] for c in detail_calls]}")
plist = {i["id"]: i for i in jget("/v1/douban/photos")[1]["items"]}
ok(plist["2000"]["caption"] == "与某位作者合影"
   and plist["2002"]["caption"] == "与另一位作者合影" and plist["2001"]["caption"] == "", f"full title wins over the truncated list caption; no title -> empty: {plist['2001']['caption']!r}")
ok(conn.execute("SELECT caption FROM douban_photos WHERE id = '2000'").fetchone()["caption"] == "图0的说明", "the truncated caption is still kept")

# 详情页被验证页拦了（认不出是图详情页）：这张的标题没取到，显示用列表页上的说明，状态里写明
gallery.append(("2099", "被拦的那张的说明…", (4000, 3000)))
douban.run(conn)
ok("1 张图的完整标题没取到" in status()["message"] and {i["id"]: i for i in jget("/v1/douban/photos")[1]["items"]}["2099"]["caption"] == "被拦的那张的说明…",
   f"a photo whose detail page can't be read falls back to the list caption: {status()['message'][-40:]}")
gallery.pop()
douban.run(conn)

# 作品的展示信息（作品说明、配图、专站链接），存站点库
put("/v1/admin/featured", {"ids": ["1001"]})
s_, items = jget("/v1/douban/works")
w = {i["id"]: i for i in items["items"]}
ok(w["1001"]["showcase"] == {"intro": "", "link": "", "photo": None} and w["1000"]["showcase"] == {"intro": "", "link": "", "photo": None}, "no showcase saved yet -> empty")
SC = {"1001": {"intro": "这本书的\r\n简介  ", "photo": "2001", "link": "https://example.com/book"}, "1000": {"intro": "", "photo": "", "link": ""}}
s_, saved = put("/v1/admin/featured", {"ids": ["1001"], "showcase": SC})
ok(s_ == 200 and saved["showcase"] == {"1001": {"intro": "这本书的\n简介", "photo": "2001", "link": "https://example.com/book"}}, f"saved (CRLF folded, trimmed, all-empty entry dropped): {saved}")
w = {i["id"]: i for i in jget("/v1/douban/works")[1]["items"]}
ok(w["1001"]["showcase"] == {"intro": "这本书的\n简介", "link": "https://example.com/book", "photo": {"id": "2001", "width": 1619, "height": 1080, "caption": ""}} and w["1001"]["featured"]
   and w["1000"]["showcase"]["photo"] is None, f"works carry the showcase with the photo's size: {w['1001']['showcase']}")
s_, same = put("/v1/admin/featured", {"ids": ["1001", "1002"]})
ok(s_ == 200 and "showcase" not in same and jget("/v1/douban/works")[1]["items"][1]["showcase"]["link"] == "https://example.com/book", "ids only: the saved showcase is untouched")
bad = lambda sc: put("/v1/admin/featured", {"ids": ["1001"], "showcase": sc})
ok(bad({"1001": {"photo": "9999"}})[1]["error"] == "unknown_photo" and bad({"9999": {"intro": "x"}})[1]["error"] == "unknown_work"
   and bad({"1001": {"link": "javascript:alert(1)"}})[1]["error"] == "bad_link" and bad({"1001": {"link": "https://a b"}})[1]["error"] == "bad_link"
   and bad({"1001": {"link": "ftp://example.com/x"}})[1]["error"] == "bad_link" and bad({"1001": {"link": "https://x.com/" + "a" * 500}})[1]["error"] == "bad_link"
   and bad({"1001": {"intro": "字" * 2001}})[1]["error"] == "intro_too_long" and bad({"1001": {"intro": 5}})[1]["error"] == "bad_showcase"
   and bad({"1001": "x"})[1]["error"] == "bad_showcase" and bad([])[1]["error"] == "bad_showcase", "bad photo / link / length / shape refused as a whole")
ok(jget("/v1/douban/works")[1]["items"][1]["showcase"]["intro"] == "这本书的\n简介", "a refused save changes nothing")
ok(bad({"1001": {"intro": "字" * 2000, "link": "http://example.com/a?b=1#c"}})[0] == 200, "2000 characters and an http link with query and fragment are fine")
bad({"1001": {"intro": "要留下", "photo": "2001", "link": ""}})
# 配图后来从图库里没了：展示信息里的 photo 变成 null（页面按没配图算）
gallery[:] = [g for g in gallery if g[0] != "2001"]
douban.run(conn)
w = {i["id"]: i for i in jget("/v1/douban/works")[1]["items"]}
ok(w["1001"]["showcase"]["photo"] is None and w["1001"]["showcase"]["intro"] == "要留下" and raw("/v1/douban/photos/2001")[0] == 404
   and "2001" not in [i["id"] for i in jget("/v1/douban/photos")[1]["items"]], "a photo gone from the gallery: not offered, image 404, showcase falls back to no photo")
ok(bad({"1001": {"photo": "2001"}})[1]["error"] == "unknown_photo", "and can't be picked any more")
# 图库取不到：作品列表照常、图库用上次存的
gallery_down[0] = True
r = douban.run(conn)
ok(status()["state"] == "ok" and "图库没取成" in status()["message"] and len(jget("/v1/douban/photos")[1]["items"]) == 5, f"gallery down: works fine, the stored photos stay: {status()['message'][:80]}")
gallery_down[0] = False
gallery[:] = []

srv.shutdown()
conn.close()
env.finish()
