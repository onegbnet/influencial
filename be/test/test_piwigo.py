"""用本机起的假 Piwigo 测 piwigo.run（字段、尺寸对照、缩略图路径、相册树的顺序、不收「未归入相册」和合集、评论、相机参数和地点、
出错不动旧数据），再测 /v1/piwigo/… 的接口和取图。不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_piwigo.py"""

import json, os, sys, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))

KINDS = ("square", "thumb", "2small", "xsmall", "small", "medium", "large", "xlarge", "xxlarge", "3xlarge", "4xlarge")


def photo(i, taken, posted, name):
    sizes = {k: {"path": f"i.php?/upload/{i}-{k}.jpg", "width": 100 + n, "height": 80 + n} for n, k in enumerate(KINDS)}
    sizes["square"]["path"] = f"_data/i/upload/{i}-sq.jpg"   # 已经做出来的缩略图给的是缓存路径
    return {"id": i, "name": name, "comment": "line1\r\nline2", "date_creation": taken, "date_available": posted,
            "lastmodified": "2026-12-10 19:00:00", "sizes": sizes}


PHOTOS = [photo(1, "2006-04-10 12:58:42", "2006-04-10 20:00:00", "Abraham"), photo(2, "2009-01-28 16:18:18", "2009-01-31 02:00:00", "")]
PHOTOS[0]["tags"] = ["city", "life"]
PHOTOS[1].update(license="cc0-1.0", media="video", video="_data/influencial_video/2.mp4", taken_offset="-07:00", latitude="31.500000", longitude="121.000000")


def album(i, name, parent, rank, cover=None):
    return {"id": str(i), "name": name, "comment": "", "id_uppercat": parent, "global_rank": rank, "representative_picture_id": cover}


TREE = {
    "albums": [album(12, "Second", "10", "1.2"), album(10, "A collection", None, "1"), dict(album(11, "First", "10", "1.1", "2"), created="2005-01-02 08:00:00", hit="7"),
               album(99, "未归入相册", None, "2")],
    "members": [{"category_id": "11", "image_id": "2"}, {"category_id": "11", "image_id": "1"}, {"category_id": "12", "image_id": "1"},
                {"category_id": "99", "image_id": "2"}],
    "comments": [{"id": "1", "image_id": "1", "date": "2006-04-11 08:00:00", "author": "Ann", "content": "nice"}],
}
EXIF = {1: ({"Make": "Canon", "Model": "EOS 40D", "FNumber": "28/10", "ExposureTime": "10/2500", "FocalLength": "180/10",
             "ISOSpeedRatings": "100", "FocalLengthIn35mmFilm": "29", "ExposureBiasValue": "-2/3", "ExposureProgram": "3",
             "MeteringMode": "5", "WhiteBalance": "0", "Flash": "16"}, "123"),
        2: ({}, None)}
state = {"broken": False, "exif_calls": 0}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(500 if state["broken"] else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.endswith(".mp4"):
            part = self.headers["Range"]
            body = b"2345" if part else b"0123456789"
            self.send_response(206 if part else 200)
            for k, v in (("Content-Type", "video/mp4"), ("Content-Length", str(len(body))), ("Accept-Ranges", "bytes"),
                         *((("Content-Range", "bytes 2-5/10"),) if part else ())):
                self.send_header(k, v)
            self.end_headers()
            return self.wfile.write(body)
        self.reply(b"JPEG " + self.path.encode(), "image/jpeg")

    def do_POST(self):
        q = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        method = q["method"][0]
        if method == "pwg.session.login":
            result = True if q["password"][0] == "p" else None
        elif method == "influencial.site.photos":
            result = {"photos": PHOTOS[int(q["offset"][0]):][:int(q["limit"][0])]}
        elif method == "influencial.site.albums":
            result = TREE
        elif method == "influencial.hit":
            state.setdefault("hits", []).append((q["kind"][0], q["id"][0]))
            result = True
        else:
            state["exif_calls"] += 1
            result = {"images": [{"id": int(i), "tags": EXIF[int(i)][0], "flickr_id": EXIF[int(i)][1]} for i in q["image_id[]"]]}
        self.reply({"stat": "ok", "result": result})


srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
config["piwigo"].update(base=f"http://127.0.0.1:{srv.server_address[1]}", no_album="99")
json.dump(config, open(common.CONFIG_FILE, "w"))

import api, piwigo, store
piwigo.ENV_FILE = env.data / "piwigo.env"
piwigo.ENV_FILE.write_text("PIWIGO_READER=后端\nPIWIGO_READER_PASSWORD=p\n")
conn = store.connect(init=True)
conn.execute("INSERT INTO flickr_photos (id, title, description, media, date_taken, uploaded_at, updated_at, tags, sizes, location, raw,"
             " first_seen_at, last_seen_at) VALUES ('123', '', '', 'photo', '', 0, 0, '[]', '{}', %s, '{}', 0, 0)",
             (json.dumps({"latitude": 31, "longitude": 121, "locality": "Shanghai"}),))
conn.commit()

ok(piwigo.run(conn) is None, "sync ok")
rows = {r["id"]: r for r in conn.execute("SELECT * FROM piwigo_photos").fetchall()}
a, b = rows["1"], rows["2"]
ok(set(rows) == {"1", "2"} and a["title"] == "Abraham" and a["description"] == "line1\nline2" and a["date_taken"] == "2006-04-10T04:58:42Z" and b["date_taken"] == "2009-01-28T23:18:18Z"
   and a["uploaded_at"] == 1144670400, "fields; posted time read in Piwigo's time zone, capture time to UTC by its offset (default +08:00)")
ok(a["tags"] == ["city", "life"] and b["tags"] == [], "tags from Piwigo")
ok(a["sizes"]["l"]["url"] == "piwigo:xxlarge" and set(a["sizes"]) == set("sq t s n w m z c l h k".split()) and a["raw"]["paths"]["square"] == "i.php?/upload/1-sq.jpg",
   "one Piwigo derivative per size; cached derivative path goes back through i.php")
ok(a["exif"]["tags"] == {"Make": "Canon", "Model": "EOS 40D", "ISO": "100", "FocalLength": "18 mm", "FNumber": "2.8", "ExposureTime": "1/250",
                         "FocalLengthIn35mmFormat": "29 mm", "ExposureCompensation": "-2/3", "ExposureProgram": "Aperture-priority AE",
                         "MeteringMode": "Multi-segment", "WhiteBalance": "Auto", "Flash": "Off, Did not fire"}
   and a["location"]["locality"] == "Shanghai", "exif formatted; place name from the old Flickr data")
ok(b["exif"] is None and b["location"] == {"latitude": 31.5, "longitude": 121.0, "accuracy": 16}, "coordinates from Piwigo when there is no place name")
albums = conn.execute("SELECT * FROM piwigo_albums ORDER BY position").fetchall()
ok([x["title"] for x in albums] == ["First", "Second"] and albums[0]["photos"] == ["2", "1"] and albums[0]["primary_photo"] == "2"
   and albums[1]["primary_photo"] == "1", "albums in tree order; collections and the no-album bucket left out")
ok(albums[0]["created_at"] == 1104624000 and albums[1]["created_at"] == a["uploaded_at"], "album creation time as recorded, else the earliest photo")
calls = state["exif_calls"]
piwigo.run(conn)
ok(state["exif_calls"] == calls, "exif asked only for new photos")

made = []
real, piwigo.image = piwigo.image, made.append
piwigo.make_thumbs([{"id": 7, "sizes": {"square": {"path": "_data/i/upload/7-sq.jpg"}, "xxlarge": {"path": "i.php?/upload/7-xx.jpg"},
                                       "large": {"path": "i.php?/upload/7-xx.jpg"}, "thumb": {"path": "i.php?/upload/7-th.jpg"}}}])
piwigo.image = real
ok(made == ["i.php?/upload/7-xx.jpg"], "only the missing thumbnails the pages use, each file once")

p = api.flickr_photo(conn, "1", "piwigo")
ok(p["url"] == "" and not p["gone"] and [x["title"] for x in p["albums"]] == ["First", "Second"]
   and p["comments"] == [{"date": "2006-04-11T00:00:00Z", "author": "Ann", "content": "nice"}], "photo endpoint with comments")
ok(p["license"] == "by-sa-4.0" and api.flickr_photo(conn, "2", "piwigo")["license"] == "cc0-1.0", "licence from Piwigo, config default when not recorded")
ok([i["id"] for i in api.flickr_stream(conn, "1", {}, "piwigo")["items"]] == ["1", "2"], "stream by posted time")
ok(api.flickr_album(conn, "11", {}, "piwigo")["total"] == 2 and len(api.flickr_random(conn, {}, "piwigo")["items"]) == 2
   and len(api.flickr_albums(conn, {}, "piwigo")["items"]) == 2, "album, random and list")
col = api.piwigo_collection(conn, "10")
ok(col["title"] == "A collection" and [x["title"] for x in col["albums"]] == ["First", "Second"] and col["album_count"] == 2
   and col["collections"] == [] and col["parents"] == [] and col["primary"] == "2" and col["updated_at"] == col["albums"][0]["updated_at"],
   "collection page lists its albums")
ok([x["id"] for x in api.flickr_album(conn, "11", {}, "piwigo")["collections"]] == ["10"], "album knows the collection it is in")
tree = [{"id": i, "name": f"n{i}", "comment": "", "id_uppercat": up, "global_rank": rank} for i, up, rank in
        (("1", None, "1"), ("2", "1", "1.1"), ("3", "2", "1.1.1"), ("4", None, "2"), ("5", "4", "2.1"), ("6", None, "3"), ("7", None, "4"))]
cl = piwigo.collection_list(tree, {"3", "5"}, [{"album_id": "3", "collection_id": "4"}, {"album_id": "9", "collection_id": "6"}])
ok([(c["id"], c["parent"], c["albums"], c["also"]) for c in cl] ==
   [("1", None, [], []), ("2", "1", ["3"], []), ("4", None, ["5"], ["3"])], "collections: two levels, second home, empty ones left out")
nodes = {c["id"]: c for c in cl}
ok(api._collection_chain(nodes, "2") == ["2", "1"], "chain goes up level by level")
index = api.piwigo_index(conn)
data, ctype, etag = api.piwigo_image(index, "1", {"size": ["l"]})
ok(data == b"JPEG /i.php?/upload/1-xxlarge.jpg" and ctype == "image/jpeg", "image fetched from piwigo")
def seg(mark, body):
    return bytes([0xFF, mark]) + (len(body) + 2).to_bytes(2, "big") + body


jfif, exif, icc, iptc, scan = seg(0xE0, b"JFIF\0"), seg(0xE1, b"Exif\0\0gps"), seg(0xE2, b"ICC_PROFILE\0"), seg(0xED, b"Photoshop"), seg(0xDA, b"\1") + b"\xff\xe1pixels\xff\xd9"
ok(piwigo.strip_metadata(b"\xff\xd8" + jfif + exif + icc + iptc + scan) == b"\xff\xd8" + jfif + icc + scan
   and piwigo.strip_metadata(b"PNG...") == b"PNG..." and piwigo.strip_metadata(b"\xff\xd8\xff") == b"\xff\xd8\xff", "served images carry no EXIF/XMP/IPTC; colour profile and pixels untouched")
ok(api.piwigo_image(index, "1", {"size": ["l"]}, etag) == (None, "", etag), "same version -> nothing fetched")
for args, why in ((("3", {}), "unknown photo has no image"), (("1", {"size": ["o"]}), "original is never served")):
    try:
        api.piwigo_image(index, *args)
        ok(False, why)
    except api.ApiError:
        ok(True, why)

ok(rows["2"]["media"] == "video" and rows["1"]["media"] == "photo" and api.piwigo_video_path(conn, "2") == "_data/influencial_video/2.mp4", "video row")
try:
    api.piwigo_video_path(conn, "1")
    ok(False, "a photo has no video")
except api.ApiError:
    ok(True, "a photo has no video")
with piwigo.open_video("_data/influencial_video/2.mp4", "bytes=2-5") as part:
    ok(part.status == 206 and part.read() == b"2345" and part.headers["Content-Range"] == "bytes 2-5/10", "range passed through")

state["broken"] = True
ok(piwigo.run(conn) == piwigo.RETRY, "piwigo down -> retry")
ok(conn.execute("SELECT count(*) AS n FROM piwigo_photos").fetchone()["n"] == 2, "old rows kept")
state["broken"] = False
for path in ("/photo/12", "/album/370/", "/photo/random", "/photo/50000000001", "/album/12/x", "/", None):
    piwigo.count_visit(path)
piwigo._hits.join()
ok(state.get("hits") == [("photo", "12"), ("album", "370")], "a photo or album page visit adds one view in Piwigo, nothing else does")
conn.close()
srv.shutdown()
env.finish()
