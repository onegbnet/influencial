"""用假的 YouTube 接口测 youtube.run，再测 B站和 YouTube 的对照表（后台存、取）和合起来的视频接口，不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_youtube.py"""

import json, os, sys, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["videos"]["on_site"] = True
config["youtube"]["channel"] = ""
json.dump(config, open(common.CONFIG_FILE, "w"))
import api, bilibili, store, youtube
youtube.PAUSE = 0
youtube.PER_PAGE = 2

calls = []
fail = {}
VIDEOS = {
    "yt_aaaaaaaa": {"privacy": "public", "title": "Sunrise of Mui Ne", "duration": "PT1H1M29S", "published": "2024-03-19T12:00:00Z",
                    "thumbs": {"high": {"url": "https://i.ytimg.com/vi/yt_aaaaaaaa/hqdefault.jpg", "width": 480, "height": 360},
                               "maxres": {"url": "https://i.ytimg.com/vi/yt_aaaaaaaa/maxresdefault.jpg", "width": 1280, "height": 720}}},
    "yt_bbbbbbbb": {"privacy": "public", "title": "Only on YouTube", "duration": "PT45S", "published": "2024-03-20T00:00:00Z",
                    "thumbs": {"high": {"url": "https://i.ytimg.com/vi/yt_bbbbbbbb/hqdefault.jpg", "width": 480, "height": 360}}},
    "yt_cccccccc": {"privacy": "unlisted", "title": "Unlisted", "duration": "PT1M", "published": "2024-03-21T00:00:00Z", "thumbs": {}},
}


def fake_call(key, method, **params):
    calls.append((key, method, params))
    if "bad" in fail:
        raise youtube.AuthError("HTTP 400：API key not valid")
    if method == "channels":
        if params.get("forHandle") == "@owner" or params.get("id") == "UCowner":
            return {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UUowner"}}}]}
        return {"items": []}
    if method == "playlistItems":
        ids = list(VIDEOS)
        start = int(params.get("pageToken") or 0)
        page = ids[start:start + params["maxResults"]]
        nxt = start + params["maxResults"]
        return {"items": [{"contentDetails": {"videoId": i}} for i in page], **({"nextPageToken": str(nxt)} if nxt < len(ids) else {})}
    if method == "videos":
        out = []
        for i in params["id"].split(","):
            v = VIDEOS[i]
            out.append({"id": i, "status": {"privacyStatus": v["privacy"]}, "contentDetails": {"duration": v["duration"]},
                        "snippet": {"title": v["title"], "description": v["title"] + " desc", "publishedAt": v["published"], "thumbnails": v["thumbs"]}})
        return {"items": out}
    raise AssertionError(method)


youtube._call = fake_call
conn = store.connect(init=True)
def status(): return store.job_statuses(conn)["youtube"]
os.makedirs(env.data / "secrets", exist_ok=True)
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.write_text("")

ok(youtube.duration_seconds("PT1H1M29S") == 3689 and youtube.duration_seconds("PT45S") == 45 and youtube.duration_seconds("P1DT1S") == 86401
   and youtube.duration_seconds("P0D") == 0 and youtube.duration_seconds("") == 0, "ISO 8601 durations to seconds")
ok(youtube._unix("2024-03-19T12:00:00Z") == 1710849600, "publishedAt (UTC) to unix seconds")

# 没填频道：error；没 key：no_secret；都不调接口
r = youtube.run(conn)
ok(r == youtube.RETRY and status()["state"] == "error" and "youtube.channel" in status()["message"] and not calls, "no channel -> error")
config["youtube"]["channel"] = "@owner"
json.dump(config, open(common.CONFIG_FILE, "w"))
r = youtube.run(conn)
ok(r == youtube.RETRY and status()["state"] == "no_secret" and not calls, "no key -> no_secret")
SECRETS.write_text("YOUTUBE_API_KEY=k1\n")

# 正常：@名字找频道，上传列表翻页，只存公开的，缩略图挑最大的一档
r = youtube.run(conn)
rows = {r["id"]: r for r in conn.execute("SELECT * FROM youtube_videos").fetchall()}
ok(r is None and status()["state"] == "ok" and status()["videos"] == 2 and set(rows) == {"yt_aaaaaaaa", "yt_bbbbbbbb"},
   f"public videos only: {status()['message']}")
ok(calls[0][2].get("forHandle") == "@owner" and [c[2].get("pageToken") for c in calls if c[1] == "playlistItems"] == [None, "2"]
   and all(c[0] == "k1" for c in calls), "handle lookup, uploads paged through with the key")
ok(rows["yt_aaaaaaaa"]["thumbnail"].endswith("maxresdefault.jpg") and rows["yt_aaaaaaaa"]["thumbnail_width"] == 1280
   and rows["yt_aaaaaaaa"]["duration"] == 3689 and rows["yt_bbbbbbbb"]["thumbnail"].endswith("hqdefault.jpg"), "largest thumbnail, duration")
config["youtube"]["channel"] = "UCowner"
json.dump(config, open(common.CONFIG_FILE, "w"))
calls.clear()
youtube.run(conn)
ok(calls[0][2].get("id") == "UCowner" and status()["state"] == "ok", "channel id works too")
config["youtube"]["channel"] = "@nobody"
json.dump(config, open(common.CONFIG_FILE, "w"))
ok(youtube.run(conn) == youtube.RETRY and status()["state"] == "error" and "找不到频道" in status()["message"], "unknown channel -> error")
config["youtube"]["channel"] = "@owner"
json.dump(config, open(common.CONFIG_FILE, "w"))
fail["bad"] = 1
ok(youtube.run(conn) == youtube.RETRY and status()["state"] == "auth_invalid", "bad key -> auth_invalid")
fail.clear()
youtube.run(conn)

# B站这边两个视频：一个跟 YouTube 配对，一个只在 B站
t = common.now()
bilibili.save_videos(conn, [
    {"bvid": "BV1aaaaaaaaa", "aid": 1, "title": "越南行记 美奈日出", "description": "", "cover": "https://i0.hdslb.com/bfs/archive/a.jpg",
     "duration": 3689, "published_at": 1710901102, "view_count": 42, "raw": {}},
    {"bvid": "BV1bbbbbbbbb", "aid": 2, "title": "只在 B站", "description": "", "cover": "https://i0.hdslb.com/bfs/archive/b.jpg",
     "duration": 100, "published_at": 1710901000, "view_count": 1, "raw": {}}], t)
bilibili.save_collections(conn, [{"id": "ss1", "kind": "season", "name": "合集", "description": "", "cover": "", "position": 0,
                                  "videos": ["BV1aaaaaaaaa", "BV1bbbbbbbbb"], "raw": {}}], t)
store.kv_set(conn, "bilibili:last_full_list_at", t)
store.kv_set(conn, "bilibili:collections_last_full_list_at", t)

# API
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
SECRETS.write_text("YOUTUBE_API_KEY=k1\nINFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + env.extra_schema("PROD_") + env.source_readonly())


def req(path, token="tok", body=None):
    h = {"Authorization": f"Bearer {token}"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(base + path, data=data, headers=h, method="PUT" if body is not None else "GET")
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# 后台：还没配过是空表；页面要的两边视频都给
s, body = req("/v1/admin/video-pairs", "adm")
ok(s == 200 and body["pairs"] == [] and [v["bvid"] for v in body["bilibili"]] == ["BV1aaaaaaaaa", "BV1bbbbbbbbb"]
   and [v["id"] for v in body["youtube"]] == ["yt_bbbbbbbb", "yt_aaaaaaaa"], f"admin page data: {s}")
ok(req("/v1/admin/video-pairs", "tok")[0] == 401 or req("/v1/admin/video-pairs", "tok")[0] == 403, "read token can't read the admin table")
ok(req("/v1/admin/video-pairs", "adm", {"pairs": [{"bilibili": "BV1nothere00", "youtube": "yt_aaaaaaaa"}]})[0] == 400
   and req("/v1/admin/video-pairs", "adm", {"pairs": [{"bilibili": "BV1aaaaaaaaa", "youtube": "yt_aaaaaaaa"},
                                                       {"bilibili": "BV1bbbbbbbbb", "youtube": "yt_aaaaaaaa"}]})[1]["error"] == "duplicate"
   and req("/v1/admin/video-pairs", "adm", {"pairs": [{"bilibili": "bad", "youtube": "yt_aaaaaaaa"}]})[1]["error"] == "bad_pairs",
   "unknown video, duplicate, bad format rejected")
s, body = req("/v1/admin/video-pairs", "adm", {"pairs": [{"bilibili": "BV1aaaaaaaaa", "youtube": "yt_aaaaaaaa"}]})
ok(s == 200 and body["pairs"] == [{"bilibili": "BV1aaaaaaaaa", "youtube": "yt_aaaaaaaa"}], "pairs saved")
ok(req("/v1/videos/pairs")[1]["pairs"] == [{"bilibili": "BV1aaaaaaaaa", "youtube": "yt_aaaaaaaa"}], "public pairs map")

# 合起来的视频（首页影像栏视频那一格的条目，items.py 的 video.work）：配了对的一条带两份（地理位置中立：大陆看 B站、别处看 YouTube），
# 只在 B站、只在 YouTube 的各一条；只在 YouTube 的大陆访客看不到
import items
items.CACHE_SECONDS = 0
sconn = store.connect_site("prod")
def works():
    return items.load(conn, sconn, "video.work")
kinds = sorted("|".join(v["platform"] + ":" + v["id"] for v in w["variant"]) for w in works())
ok(kinds == ["bilibili:BV1aaaaaaaaa|youtube:yt_aaaaaaaa", "bilibili:BV1bbbbbbbbb", "youtube:yt_bbbbbbbb"], f"works merged by the pairs: {kinds}")
w = {w["variant"][0]["id"]: w for w in works()}
ok(w["BV1aaaaaaaaa"]["variant"][0]["preferRegion"] == ["CN"] and w["BV1aaaaaaaaa"]["variant"][1]["preferRegion"] == ["*"]
   and w["BV1aaaaaaaaa"]["variant"][1]["url"] == "/video/yt_aaaaaaaa" and "region" not in w["BV1aaaaaaaaa"]
   and w["yt_bbbbbbbb"]["region"] == {"deny": ["CN"]}, "variants carry their regions; youtube-only works are not for the mainland")
s, one = req("/v1/videos/yt_aaaaaaaa")
ok(s == 200 and one["bilibili"]["bvid"] == "BV1aaaaaaaaa" and one["youtube"]["url"] == "https://www.youtube.com/watch?v=yt_aaaaaaaa"
   and [c["id"] for c in one["collections"]] == ["ss1"], "lookup by the YouTube id gives both and the B站 collections")
s, one = req("/v1/videos/BV1aaaaaaaaa")
ok(s == 200 and one["youtube"]["id"] == "yt_aaaaaaaa", "lookup by the B站 id gives the YouTube one too")
s, one = req("/v1/videos/BV1bbbbbbbbb")
ok(s == 200 and one["youtube"] is None and req("/v1/videos/yt_bbbbbbbb")[1]["bilibili"] is None, "unpaired ones")
ok(req("/v1/videos/BV1nothere00")[0] == 404 and req("/v1/videos/zzzzzzzzzzz")[0] == 404 and req("/v1/videos/x")[0] == 404, "unknown -> 404")
ok(req("/v1/status")[1]["youtube"] == {"videos": 2}, "status has youtube count")

# 视频暂时不在网站上显示（所有者定的，照常抓取）：videos.on_site 关着时，各视频接口的列表是空的、单个回 404，后台的对照表不受影响；每次请求现读
config["videos"]["on_site"] = False
json.dump(config, open(common.CONFIG_FILE, "w"))
empty = {"/v1/bilibili/random?n=10": "items", "/v1/bilibili/collections": "items"}
ok(all(req(p)[0] == 200 and req(p)[1][k] == [] for p, k in empty.items()) and req("/v1/videos/pairs")[1] == {"pairs": []}
   and works() == [] and items.load(conn, None, "zhihu.zvideo") == [], "video lists (and the homepage's video items) are empty while hidden")
ok(all(req(p)[0] == 404 for p in ["/v1/videos/BV1aaaaaaaaa", "/v1/videos/yt_aaaaaaaa", "/v1/bilibili/videos/BV1aaaaaaaaa", "/v1/bilibili/collections/ss1"]), "single videos and collections -> 404 while hidden")
s, adm = req("/v1/admin/video-pairs", "adm")
ok(s == 200 and [v["bvid"] for v in adm["bilibili"]] == ["BV1aaaaaaaaa", "BV1bbbbbbbbb"], "the admin pairing page still sees everything")
ok(req("/v1/flickr/random")[0] == 200, "other endpoints unaffected")
config["videos"]["on_site"] = True
json.dump(config, open(common.CONFIG_FILE, "w"))
ok(req("/v1/videos/BV1aaaaaaaaa")[0] == 200 and len(works()) == 3, "turned back on, no restart needed")
sconn.close()

srv.shutdown()
conn.close()
env.finish()
