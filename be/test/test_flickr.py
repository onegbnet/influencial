"""用假的 Flickr 接口测 flickr.run 的几种情况（照片、相册和成员、合集）和 API 的 Flickr 接口，不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_flickr.py"""

import http.client, itertools, json, os, sys, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["flickr"]["user_id"] = "12345678@N00"
json.dump(config, open(common.CONFIG_FILE, "w"))
import api, flickr, flickr_details, store
flickr.PAUSE = 0

calls = []
photos = {}
albums = {}
tree = []
fail = {}
# 拍摄参数：照片号 → getExif 的 photo（"hidden" 是所有者设成不公开）；地点：照片号 → getLocation 的 location
exifs = {}
places = {}


def photo(i, video=False, no_o=False):
    p = {"id": str(50000 + i), "title": f"照片{i}", "description": {"_content": f"说明{i}"}, "datetaken": f"2024-0{1 + i % 9}-1{i % 10} 12:00:00",
         "dateupload": str(1700000000 + i), "lastupdate": str(1700001000 + i), "tags": "travel 2024" if i % 2 else "",
         "media": "video" if video else "photo", "secret": "abc", "server": "65535",
         "url_m": f"https://live.staticflickr.com/65535/{50000 + i}_abc.jpg", "width_m": "500", "height_m": "333",
         "url_z": f"https://live.staticflickr.com/65535/{50000 + i}_abc_z.jpg", "width_z": "640", "height_z": "427",
         "url_k": f"https://live.staticflickr.com/65535/{50000 + i}_kkk_k.jpg", "width_k": "2048", "height_k": "1365",
         # extras 的 geo：没有地点的经纬度是 0
         "latitude": 31.198 if i == 4 else 0, "longitude": 121.437 if i == 4 else 0, "accuracy": 16 if i == 4 else 0}
    if not no_o:
        p.update({"url_o": f"https://live.staticflickr.com/65535/{50000 + i}_def_o.jpg", "width_o": "6000", "height_o": "4000"})
    return p


def album(aid, members, updated, title):
    return {"meta": {"id": aid, "owner": "12345678@N00", "primary": members[0], "secret": "s", "server": "1", "farm": 1,
                     "photos": str(len(members)), "videos": 0, "title": {"_content": title}, "description": {"_content": title + "的说明"},
                     "date_create": "1600000000", "date_update": str(updated)},
            "members": list(members)}


def page_of(outer, inner, items, params):
    per, page = int(params["per_page"]), int(params["page"])
    pages = max(1, -(-len(items) // per))
    # 相册成员的接口把页数给成字符串，照样认。
    return {"stat": "ok", outer: {"page": page, "pages": str(pages) if outer == "photoset" else pages, "total": len(items),
                                  inner: items[(page - 1) * per:page * per]}}


def fake_call(key, method, **params):
    calls.append((key, method, params))
    if "bad" in fail:
        raise flickr.AuthError("code 100：Invalid API Key")
    if "down" in fail or fail.get("method") == method:
        raise flickr.FetchError("HTTP 500：" + method)
    if method == "flickr.people.getPhotos":
        return page_of("photos", "photo", sorted(photos.values(), key=lambda p: p["id"]), params)
    if method == "flickr.photosets.getList":
        return page_of("photosets", "photoset", [a["meta"] for a in albums.values()], params)
    if method == "flickr.photosets.getPhotos":
        a = albums[params["photoset_id"]]
        if a.get("broken"):
            raise flickr.FetchError("HTTP 500：flickr.photosets.getPhotos")
        return page_of("photoset", "photo", [{"id": i, "secret": "x", "isprimary": "0"} for i in a["members"]], params)
    if method == "flickr.collections.getTree":
        return {"stat": "ok", "collections": {"collection": tree}}
    if method == "flickr.photos.getExif":
        e = exifs.get(params["photo_id"], EXIF)
        if e == "hidden":
            raise flickr.FetchError("flickr.photos.getExif 报错 code 2：Permission denied", 2)
        return {"stat": "ok", "photo": {"id": params["photo_id"], **e}}
    if method == "flickr.photos.geo.getLocation":
        if params["photo_id"] not in places:
            raise flickr.FetchError("flickr.photos.geo.getLocation 报错 code 2：Photo has no location information.", 2)
        return {"stat": "ok", "photo": {"id": params["photo_id"], "location": places[params["photo_id"]]}}
    raise AssertionError(method)


def tag(space, name, raw, clean=None):
    e = {"tagspace": space, "tagspaceid": 0, "tag": name, "label": name, "raw": {"_content": raw}}
    if clean:
        e["clean"] = {"_content": clean}
    return e


# getExif 的样子：同一个字段厂商私有的那组排在前面也要认标准 EXIF 的；过长的私有数据不存
EXIF = {"camera": "Canon EOS 5D Mark II", "exif": [
    tag("IFD0", "Make", "Canon"), tag("IFD0", "Model", "Canon EOS 5D Mark II"),
    tag("Canon", "WhiteBalance", "Daylight"), tag("ExifIFD", "WhiteBalance", "Auto"),
    tag("ExifIFD", "ExposureTime", "1/250", "0.004 sec (1/250)"), tag("ExifIFD", "FNumber", "2.8", "f/2.8"),
    tag("ExifIFD", "ExposureProgram", "Aperture-priority AE"), tag("ExifIFD", "ISO", "200"),
    tag("ExifIFD", "FocalLength", "50.0 mm", "50 mm"), tag("ExifIFD", "Flash", "Off, Did not fire"),
    tag("Canon", "ColorData", "x" * 500), tag("ExifIFD", "LensModel", "EF50mm f/1.4 USM"), tag("ExifIFD", "Software", "")]}


def called(method): return [c for c in calls if c[1] == method]



# _call：传到一半断了当场重取，几次都不行才算失败；HTTP 错误码（限流）不重取。
class FakeResp:
    def __init__(self, data): self.data = data
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self, n): return self.data


def serve(*answers):
    """按顺序回这几样（字节当响应体，异常照抛），返回 (_call 的结果或异常, 请求了几次)。"""
    left, n = list(answers), [0]

    def fake_urlopen(req, timeout=None):
        n[0] += 1
        v = left.pop(0)
        if isinstance(v, Exception):
            raise v
        return FakeResp(v)

    real, urllib.request.urlopen = urllib.request.urlopen, fake_urlopen
    try:
        return flickr._call("k", "m"), n[0]
    except flickr.FetchError as e:
        return e, n[0]
    finally:
        urllib.request.urlopen = real


flickr.ATTEMPT_PAUSE = 0
good, half = b'{"stat": "ok"}', b'{"stat": "o'
ok(serve(half, good) == ({"stat": "ok"}, 2), "truncated response is fetched again")
ok(serve(http.client.IncompleteRead(b""), good) == ({"stat": "ok"}, 2), "broken transfer is fetched again")
r, n = serve(half, half, half)
ok(n == 3 and "不是 JSON" in str(r), "gives up after ATTEMPTS")
r, n = serve(urllib.error.HTTPError("u", 429, "too many", {}, None))
ok(n == 1 and "429" in str(r), "HTTP errors are not retried")

flickr._call = fake_call
flickr.PER_PAGE = 3
conn = store.connect(init=True)
def status(): return store.job_statuses(conn)["flickr"]
os.makedirs(env.data / "secrets", exist_ok=True)
SECRETS = env.data / "secrets" / "influencial.env"

# 没有 key：缺凭证，不调接口
r = flickr.run(conn)
ok(r == flickr.RETRY and status()["state"] == "no_secret" and not calls, f"no key -> no_secret, no calls: {status()['message']}")
SECRETS.write_text("FLICKR_API_KEY=k1\n")

# 没填 user_id：error；凭证文件里有 FLICKR_USER_ID 就用它
config["flickr"]["user_id"] = ""
json.dump(config, open(common.CONFIG_FILE, "w"))
r = flickr.run(conn)
ok(r == flickr.RETRY and status()["state"] == "error" and "用户号" in status()["message"] and not calls, "no user_id -> error, no calls")
SECRETS.write_text("FLICKR_API_KEY=k1\nFLICKR_USER_ID=99@N00\n")
fail["down"] = 1
flickr.run(conn)
ok(calls and calls[-1][2]["user_id"] == "99@N00", "user id from the credentials file when config is empty")
fail.clear(); calls.clear()
SECRETS.write_text("FLICKR_API_KEY=k1\n")
config["flickr"]["user_id"] = "12345678@N00"
json.dump(config, open(common.CONFIG_FILE, "w"))

# key 被拒
fail["bad"] = 1
r = flickr.run(conn)
ok(r == flickr.RETRY and status()["state"] == "auth_invalid", f"bad key -> auth_invalid: {status()['message']}")
fail.clear()

# 正常：照片翻完所有页；三本相册、各取一次成员；合集两层展开
for i in range(7):
    photos[str(50000 + i)] = photo(i, video=(i == 6), no_o=(i == 5))
albums["72150"] = album("72150", ["50000", "50002", "50001"], 1700000100, "相册零")
albums["72151"] = album("72151", ["50004", "59999", "50006"], 1700000200, "相册一")
albums["72152"] = album("72152", ["50005"], 1700000300, "相册二")
tree[:] = [
    {"id": "123-7216001", "title": "旅行", "description": "走过的地方", "iconlarge": "https://farm1.staticflickr.com/1/cols/7216001_l.jpg",
     "iconsmall": "https://farm1.staticflickr.com/1/cols/7216001_s.jpg",
     "collection": [{"id": "123-7216002", "title": "2024", "description": "", "iconlarge": "", "iconsmall": "",
                     "set": [{"id": "72151", "title": "相册一", "description": ""}, {"id": "72150", "title": "相册零", "description": ""}]}]},
    {"id": "123-7216003", "title": "其他", "description": "", "set": [{"id": "72152", "title": "相册二", "description": ""}]},
]
calls.clear()
r = flickr.run(conn)
rows = conn.execute("SELECT * FROM flickr_photos ORDER BY id").fetchall()
ok(r is None and status()["state"] == "ok" and status()["photos"] == 6 and status()["videos"] == 1
   and status()["albums"] == 3 and status()["collections"] == 3, f"run ok: {status()['message']}")
ok("相册 3 本（本轮取成员 3 本）" in status()["message"] and "合集 3 个" in status()["message"], f"message: {status()['message']}")
gp = called("flickr.people.getPhotos")
ok(len(gp) == 3 and all(c[2]["user_id"] == "12345678@N00" and c[0] == "k1" for c in gp) and [c[2]["page"] for c in gp] == [1, 2, 3],
   f"photos paged through all pages with key and user_id: {[c[2]['page'] for c in gp]}")
ok(len(called("flickr.photosets.getList")) == 1 and called("flickr.photosets.getList")[0][2]["user_id"] == "12345678@N00"
   and sorted(c[2]["photoset_id"] for c in called("flickr.photosets.getPhotos")) == ["72150", "72151", "72152"]
   and len(called("flickr.collections.getTree")) == 1, "album list once, members once per album, tree once")
ok(len(rows) == 7 and rows[0]["description"] == "说明0" and rows[1]["tags"] == ["travel", "2024"] and rows[0]["tags"] == []
   and rows[6]["media"] == "video" and rows[0]["media"] == "photo", "rows stored with description, tags, media")
ok(rows[0]["sizes"]["z"] == {"url": "https://live.staticflickr.com/65535/50000_abc_z.jpg", "width": 640, "height": 427}
   and set(rows[0]["sizes"]) == {"m", "z", "k", "o"} and set(rows[5]["sizes"]) == {"m", "z", "k"}, f"sizes parsed, missing original left out: {sorted(rows[5]['sizes'])}")
ok(rows[0]["uploaded_at"] == 1700000000 and rows[0]["date_taken"] == "2024-01-10 12:00:00", "times stored")
al = {r["id"]: r for r in conn.execute("SELECT * FROM flickr_albums").fetchall()}
ok([al[k]["position"] for k in ("72150", "72151", "72152")] == [0, 1, 2] and al["72150"]["photos"] == ["50000", "50002", "50001"]
   and al["72150"]["photos_for"] == 1700000100 and al["72150"]["title"] == "相册零" and al["72150"]["description"] == "相册零的说明"
   and al["72150"]["photo_count"] == 3 and al["72150"]["primary_photo"] == "50000" and al["72150"]["owner"] == "12345678@N00",
   "albums stored in order with members (in album order), counts, primary photo")
co = {r["id"]: r for r in conn.execute("SELECT * FROM flickr_collections").fetchall()}
ok(co["123-7216001"]["parent_id"] is None and co["123-7216002"]["parent_id"] == "123-7216001" and co["123-7216003"]["position"] == 1
   and co["123-7216002"]["albums"] == ["72151", "72150"] and co["123-7216001"]["albums"] == [] and "collection" not in co["123-7216001"]["raw"]
   and co["123-7216001"]["icon_large"].endswith("_l.jpg"), "collection tree flattened with parent, order and albums")
t1 = int(store.kv_get(conn, "flickr:last_full_list_at"))

# 第二轮：一张照片没了、一张改了标题；相册零改了成员（更新时间变了）要重取，相册一没变不重取，相册二删了；子合集删了
flickr.now = itertools.count(t1 + 100, 10).__next__
del photos["50003"]
photos["50001"]["title"] = "改过的标题"
albums["72150"] = album("72150", ["50002", "50000"], 1700000500, "相册零")
del albums["72152"]
tree[0]["collection"] = []
calls.clear()
flickr.run(conn)
t2 = int(store.kv_get(conn, "flickr:last_full_list_at"))
gone = conn.execute("SELECT last_seen_at FROM flickr_photos WHERE id = '50003'").fetchone()["last_seen_at"]
ok(t2 > t1 and gone < t2 and conn.execute("SELECT title FROM flickr_photos WHERE id = '50001'").fetchone()["title"] == "改过的标题"
   and status()["photos"] == 5, "second round: removed photo marked gone, title refreshed")
al = {r["id"]: r for r in conn.execute("SELECT * FROM flickr_albums").fetchall()}
ok([c[2]["photoset_id"] for c in called("flickr.photosets.getPhotos")] == ["72150"] and al["72150"]["photos"] == ["50002", "50000"]
   and al["72150"]["photos_for"] == 1700000500 and "本轮取成员 1 本" in status()["message"],
   f"only the changed album's members refetched: {[c[2]['photoset_id'] for c in called('flickr.photosets.getPhotos')]}")
ok(al["72152"]["last_seen_at"] < int(store.kv_get(conn, "flickr:albums_last_full_list_at")) and status()["albums"] == 2,
   "removed album marked gone, not deleted")
ok(conn.execute("SELECT last_seen_at FROM flickr_collections WHERE id = '123-7216002'").fetchone()["last_seen_at"]
   < int(store.kv_get(conn, "flickr:collections_last_full_list_at")), "removed sub-collection marked gone")
tree[0]["collection"] = [{"id": "123-7216002", "title": "2024", "description": "", "iconlarge": "", "iconsmall": "",
                          "set": [{"id": "72151", "title": "相册一", "description": ""}, {"id": "72150", "title": "相册零", "description": ""}]}]

# 一本相册的成员取不到：这一轮记 error、一小时后重试，那本的成员留着上次的，下一轮接着取；别的照存
albums["72151"]["meta"]["date_update"] = "1700000600"
albums["72151"]["broken"] = True
r = flickr.run(conn)
row = conn.execute("SELECT photos, photos_for FROM flickr_albums WHERE id = '72151'").fetchone()
ok(r == flickr.RETRY and status()["state"] == "error" and "1 本相册的成员没取到" in status()["message"]
   and row["photos_for"] == 1700000200 and row["photos"] == ["50004", "59999", "50006"], f"member fetch fails -> error, old members kept: {status()['message']}")
albums["72151"]["broken"] = False
albums["72151"]["members"] = ["50006", "50004", "59999"]
r = flickr.run(conn)
ok(r is None and conn.execute("SELECT photos_for FROM flickr_albums WHERE id = '72151'").fetchone()["photos_for"] == 1700000600,
   "next round picks the album up")

# 合集取不到：照片和相册照存，记 error；照片列表取不到：整轮作废、last_full_list_at 不动
fail["method"] = "flickr.collections.getTree"
t3 = int(store.kv_get(conn, "flickr:collections_last_full_list_at"))
r = flickr.run(conn)
ok(r == flickr.RETRY and status()["state"] == "error" and "取合集失败" in status()["message"]
   and int(store.kv_get(conn, "flickr:collections_last_full_list_at")) == t3
   and int(store.kv_get(conn, "flickr:albums_last_full_list_at")) > t3, "tree fails -> error, albums still saved")
fail.clear()
fail["down"] = 1
t4 = int(store.kv_get(conn, "flickr:last_full_list_at"))
r = flickr.run(conn)
ok(r == flickr.RETRY and status()["state"] == "error" and int(store.kv_get(conn, "flickr:last_full_list_at")) == t4, "api down -> error, retry, list time untouched")
fail.clear()
flickr.run(conn)

# 拍摄参数和地点（flickr_details）：一轮取 per_run 张、新上传的先取；列表里有经纬度的才问地点；
# EXIF 不公开、没有地点的记成空的，不再取；只取一次：换了照片文件（secret 变了）才重取 EXIF、经纬度变了才重取地点
def dstatus(): return store.job_statuses(conn)["flickr_details"]
def details(): return {r["id"]: r for r in conn.execute("SELECT id, exif, location, exif_for, location_for FROM flickr_photos").fetchall()}
config["flickr_details"]["per_run"] = 4
json.dump(config, open(common.CONFIG_FILE, "w"))
exifs["50006"] = "hidden"
# 50005 是列表加上经纬度之前存的（raw 里没有这个字段）：也问一次地点
conn.execute("UPDATE flickr_photos SET raw = raw - 'latitude' WHERE id = '50005'")
conn.commit()
places["50004"] = {"latitude": "31.198", "longitude": "121.437", "accuracy": "16", "context": "0",
                   "neighbourhood": {"_content": "Xujiahui"}, "locality": {"_content": "Shanghai"}, "county": {"_content": ""},
                   "region": {"_content": "Shanghai"}, "country": {"_content": "China"}}
calls.clear()
r = flickr_details.run(conn)
ex = [c[2]["photo_id"] for c in called("flickr.photos.getExif")]
geo = [c[2]["photo_id"] for c in called("flickr.photos.geo.getLocation")]
ok(r is None and ex == ["50006", "50005", "50004", "50002"] and geo == ["50005", "50004"],
   f"newest first, per_run of them, location asked for the geotagged one and the one listed before geo was asked for: {ex} {geo}")
ok(dstatus()["state"] == "ok" and dstatus()["done"] == 4 and dstatus()["pending"] == 2 and "还差 2 张" in dstatus()["message"],
   f"status counts: {dstatus()['message']}")
d = details()
t = d["50004"]["exif"]["tags"]
ok(d["50004"]["exif"]["camera"] == "Canon EOS 5D Mark II" and t["WhiteBalance"] == "Auto" and t["FNumber"] == "2.8"
   and t["ExposureTime"] == "1/250" and "ColorData" not in t and "Software" not in t and d["50004"]["exif_for"] == "abc",
   f"exif tags: standard EXIF wins over maker notes, raw text kept, long and empty values dropped: {sorted(t)}")
ok(d["50004"]["location"] == {"latitude": 31.198, "longitude": 121.437, "accuracy": 16, "neighbourhood": "Xujiahui", "locality": "Shanghai",
                              "region": "Shanghai", "country": "China"} and d["50004"]["location_for"] == [31.198, 121.437]
   and d["50005"]["location"] is None and d["50005"]["location_for"] == [0, 0] and d["50002"]["location_for"] == [0, 0],
   f"location with place names, empty county left out; no geo -> null, remembered as 0,0: {d['50004']['location']}")
ok(d["50006"]["exif"] == {"camera": "", "tags": {}} and d["50006"]["exif_for"] == "abc", "exif not public -> stored empty, not retried")
calls.clear()
flickr_details.run(conn)
ok([c[2]["photo_id"] for c in called("flickr.photos.getExif")] == ["50001", "50000"] and dstatus()["pending"] == 0, "next run takes the rest")
calls.clear()
flickr_details.run(conn)
ok(not calls and dstatus()["state"] == "ok", "nothing left -> no calls")
# 改标题、标签、有人评论（Flickr 的最后修改时间变了）：不重取；50005 这回列表带上了经纬度（0, 0），跟记下的对得上，也不重取
photos["50000"]["lastupdate"] = photos["50002"]["lastupdate"] = "1700009999"
photos["50000"]["title"] = "又改了标题"
flickr.run(conn)
calls.clear()
flickr_details.run(conn)
ok(not calls, f"metadata edits don't refetch: {[c[1] for c in calls]}")
# 换了照片文件：只重取 EXIF；挪了地点：只重取地点，Flickr 不给地名也记下新的经纬度，下一轮不再问
photos["50000"]["secret"] = "new"
photos["50001"].update({"latitude": 22.3, "longitude": 114.1, "accuracy": 11})
flickr.run(conn)
calls.clear()
flickr_details.run(conn)
ok([c[2]["photo_id"] for c in called("flickr.photos.getExif")] == ["50000"] and [c[2]["photo_id"] for c in called("flickr.photos.geo.getLocation")] == ["50001"],
   f"replaced file -> exif only; moved -> location only: {[(c[1], c[2]['photo_id']) for c in calls]}")
d = details()
ok(d["50000"]["exif_for"] == "new" and d["50001"]["location"] is None and d["50001"]["location_for"] == [22.3, 114.1], "new secret and coordinates remembered")
calls.clear()
flickr_details.run(conn)
ok(not calls, "and not asked again")
# 中途连不上：已经存下的留着，记 error、一小时后重试；key 被拒：auth_invalid
photos["50001"]["secret"] = photos["50002"]["secret"] = "newer"
flickr.run(conn)
fail["method"] = "flickr.photos.getExif"
r = flickr_details.run(conn)
ok(r == flickr.RETRY and dstatus()["state"] == "error" and dstatus()["pending"] == 2, f"network error -> error, retry: {dstatus()['message']}")
fail.clear()
fail["bad"] = 1
ok(flickr_details.run(conn) == flickr.RETRY and dstatus()["state"] == "auth_invalid", "bad key -> auth_invalid")
fail.clear()
flickr_details.run(conn)
# 老库里还有 details_for（按修改时间判断要不要重取的记法）：取过的照新记法补上、去掉那一列，不因为换了记法再取一遍
conn.execute("ALTER TABLE flickr_photos ADD COLUMN details_for bigint")
conn.execute("UPDATE flickr_photos SET details_for = updated_at, exif_for = NULL, location_for = NULL WHERE exif IS NOT NULL")
conn.commit()
conn.execute(store.SCHEMA)
conn.commit()
cols = {r["column_name"] for r in conn.execute("SELECT column_name FROM information_schema.columns"
                                                " WHERE table_schema = current_schema() AND table_name = 'flickr_photos'").fetchall()}
d = details()
ok("details_for" not in cols and d["50000"]["exif_for"] == "new" and d["50004"]["location_for"] == [31.198, 121.437]
   and d["50002"]["location_for"] == [0, 0], f"old bookkeeping migrated and dropped: {d['50004']['location_for']}")
calls.clear()
flickr_details.run(conn)
geo = [c[2]["photo_id"] for c in called("flickr.photos.geo.getLocation")]
ok(not called("flickr.photos.getExif") and geo == ["50001"],
   f"migrated rows not refetched (only the one whose names Flickr didn't give is asked once more for its new spot): {geo}")

# API
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
SECRETS.write_text("FLICKR_API_KEY=k1\nINFLUENCIAL_API_TOKEN=tok\n" + env.extra_schema("PROD_") + env.source_readonly())


def get(path, token="tok"):
    h = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, headers=h), timeout=10) as resp:
            return resp.status, json.loads(resp.read()), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), e.headers


s, body, h = get("/v1/flickr/random?n=100")
ids = {x["id"] for x in body["items"]}
ok(s == 200 and len(ids) == 6 and "50003" not in ids and h["Cache-Control"] == "no-store", f"random: 6 not gone, not cacheable: {sorted(ids)}")
x = next(i for i in body["items"] if i["id"] == "50000")
ok(set(x) == {"id", "title", "description", "media", "date_taken", "uploaded_at", "updated_at", "tags", "sizes", "url", "gone"}
   and x["url"] == "https://www.flickr.com/photo.gne?id=50000" and x["uploaded_at"].endswith("Z") and x["sizes"]["m"]["width"] == 500
   and x["gone"] is False and x["sizes"]["k"]["width"] == 2048, f"item fields: {x}")
ok({i["media"] for i in get("/v1/flickr/random?n=100&media=video")[1]["items"]} == {"video"}, "media filter")
ok(get("/v1/flickr/random?media=gif")[0] == 400 and get("/v1/flickr/random?n=0")[0] == 400 and get("/v1/flickr/random", token=None)[0] == 401,
   "bad media / n -> 400, no token -> 401")
s, body, h = get("/v1/flickr/photos?limit=4")
dates = [i["date_taken"] for i in body["items"]]
ok(s == 200 and body["total"] == 6 and len(body["items"]) == 4 and dates == sorted(dates, reverse=True) and body["next_cursor"], f"list newest first: {dates}")
rest = get(f"/v1/flickr/photos?limit=4&cursor={body['next_cursor']}")[1]
ok(len(rest["items"]) == 2 and rest["next_cursor"] is None and not ({i["id"] for i in rest["items"]} & {i["id"] for i in body["items"]}), "paging completes without overlap")
ok(get("/v1/flickr/photos?include_gone=1&limit=1")[1]["total"] == 7 and get("/v1/zhihu/contents?cursor=" + body["next_cursor"])[0] == 400,
   "include_gone counts the gone one; cursor from another list rejected")

# 相册
s, body, h = get("/v1/flickr/albums")
ok(s == 200 and [a["id"] for a in body["items"]] == ["72150", "72151"] and "ETag" in h, f"albums in Flickr's order, gone one left out: {[a['id'] for a in body['items']]}")
a0 = body["items"][0]
ok(set(a0) == {"id", "title", "description", "photo_count", "video_count", "created_at", "updated_at", "primary", "cover", "url", "gone"}
   and a0["primary"] == "50002" and a0["cover"]["z"]["url"].endswith("50002_abc_z.jpg") and a0["url"] == "https://www.flickr.com/photos/12345678@N00/albums/72150"
   and a0["photo_count"] == 2 and a0["updated_at"].endswith("Z") and a0["gone"] is False, f"album fields, cover from the primary photo: {a0}")
ok(len(get("/v1/flickr/albums?include_gone=1")[1]["items"]) == 3, "include_gone gives the removed album too")
s, one, _ = get("/v1/flickr/albums/72151?limit=2")
ok(s == 200 and [p["id"] for p in one["photos"]] == ["50006", "50004"] and one["total"] == 3 and one["next_offset"] == 2,
   f"album photos in album order, paged: {[p['id'] for p in one['photos']]} total={one['total']} next={one['next_offset']}")
s, one, _ = get("/v1/flickr/albums/72151?limit=2&offset=2")
ok(s == 200 and one["photos"] == [] and one["next_offset"] is None, "a member missing from the photo table (not public) is skipped")
ok(get("/v1/flickr/albums/72152")[1]["gone"] is True and get("/v1/flickr/albums/nope")[0] == 404 and get("/v1/flickr/albums/72150?offset=-1")[0] == 400,
   "removed album still readable (gone), unknown -> 404, bad offset -> 400")

# 单张照片：带包含它的相册
s, one, h = get("/v1/flickr/photos/50004")
ok(s == 200 and one["id"] == "50004" and one["sizes"]["z"]["width"] == 640 and [a["id"] for a in one["albums"]] == ["72151"]
   and one["albums"][0]["cover"]["m"]["url"].endswith("50004_abc.jpg") and "ETag" in h, f"photo with its albums: {[a['id'] for a in one['albums']]}")
ok([a["id"] for a in get("/v1/flickr/photos/50002")[1]["albums"]] == ["72150"], "photo in one album")
ok(one["exif"]["tags"]["ISO"] == "200" and one["location"]["locality"] == "Shanghai"
   and get("/v1/flickr/photos/50006")[1]["exif"] == {"camera": "", "tags": {}} and get("/v1/flickr/photos/50005")[1]["location"] is None,
   "single photo carries exif and location")
ok([a["id"] for a in get("/v1/flickr/photos/50005")[1]["albums"]] == [] and get("/v1/flickr/photos/50003")[1]["gone"] is True
   and get("/v1/flickr/photos/1")[0] == 404, "album gone -> not listed; gone photo still readable; unknown -> 404")

# 照片流里前后各 n 张：按发布时间从早到晚，跳过不在照片流里的 50003
s, st, h = get("/v1/flickr/photos/50002/stream?n=1")
ok(s == 200 and [p["id"] for p in st["items"]] == ["50001", "50002", "50004"] and st["start"] == 2 and st["total"] == 6
   and st["items"][0]["sizes"]["m"]["width"] == 500 and "ETag" in h, f"stream around a photo, gone one skipped: {[p['id'] for p in st['items']]} start={st['start']}")
st = get("/v1/flickr/photos/50000/stream?n=2")[1]
ok([p["id"] for p in st["items"]] == ["50000", "50001", "50002"] and st["start"] == 1, f"nothing earlier than the first: {[p['id'] for p in st['items']]}")
st = get("/v1/flickr/photos/50005/stream")[1]
ok([p["id"] for p in st["items"]] == ["50000", "50001", "50002", "50004", "50005", "50006"] and st["start"] == 1 and st["total"] == 6,
   "fewer than n on both sides -> all of them")
ok(get("/v1/flickr/photos/50003/stream")[0] == 404 and get("/v1/flickr/photos/1/stream")[0] == 404
   and get("/v1/flickr/photos/50002/stream?n=0")[0] == 400, "gone or unknown photo -> 404, bad n -> 400")

# 合集
s, body, _ = get("/v1/flickr/collections")
top = body["items"]
ok(s == 200 and [c["id"] for c in top] == ["123-7216001", "123-7216003"] and [c["id"] for c in top[0]["collections"]] == ["123-7216002"]
   and top[0]["albums"] == [] and top[0]["icon"].endswith("_l.jpg") and top[0]["url"] == "https://www.flickr.com/photos/12345678@N00/collections/7216001",
   f"collection tree: {[(c['id'], [k['id'] for k in c['collections']]) for c in top]}")
sub = top[0]["collections"][0]
ok([a["id"] for a in sub["albums"]] == ["72151", "72150"] and sub["albums"][1]["cover"]["m"]["width"] == 500 and top[1]["albums"] == [],
   "albums inside collections in Flickr's order with covers; gone album left out")
ok(get("/v1/status")[1]["flickr"] == {"photos": 5, "videos": 1, "albums": 2, "collections": 3}, "status has flickr counts")

srv.shutdown()
conn.close()
env.finish()
