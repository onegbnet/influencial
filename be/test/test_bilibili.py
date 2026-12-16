"""用假的 B站接口测 bilibili.run 的几种情况（不登录只有合集和系列、登录后全部投稿、cookie 失效、被拦）、wbi 签名、
bilibili_cid.run（第一 P 的 cid）和 API 的 B站接口，
不联网（数据库用 PG 测试库）。用法：python3 be/test/test_bilibili.py"""

import json, os, sys, urllib.error, urllib.parse, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["videos"]["on_site"] = True
config["bilibili"]["mid"] = ""
json.dump(config, open(common.CONFIG_FILE, "w"))
import api, bilibili, bilibili_cid, store
bilibili.PAUSE = 0
bilibili.ARCHIVE_PAGE = 2
bilibili.UPLOAD_PAGE = 2
bilibili_cid.PAUSE = 0

calls = []
# 假数据：两个合集（一个合集、一个系列），投稿里另有一个不在任何合集里的视频
def arc(bvid, title, pub, dur=100, desc=None):
    a = {"aid": int(pub), "bvid": bvid, "title": title, "pic": f"http://i0.hdslb.com/bfs/archive/{bvid}.jpg", "duration": dur,
         "pubdate": pub, "ctime": pub, "stat": {"view": 7}}
    if desc is not None:
        a["desc"] = desc
    return a
SEASON = [arc("BV1aaaaaaaaa", "越南一", 1700000003), arc("BV1bbbbbbbbb", "越南二", 1700000002), arc("BV1ccccccccc", "越南三", 1700000001)]
SERIES = [arc("BV1bbbbbbbbb", "越南二", 1700000002, desc="系列里的简介")]
UPLOADS = [{"aid": 9, "bvid": "BV1ddddddddd", "title": "单独的投稿", "description": "投稿简介", "pic": "//i0.hdslb.com/bfs/archive/d.jpg",
            "length": "1:02:03", "created": 1700000009, "play": 42},
           {"aid": 1, "bvid": "BV1aaaaaaaaa", "title": "越南一", "description": "越南一的简介", "pic": "http://i0.hdslb.com/bfs/archive/a.jpg",
            "length": "01:40", "created": 1700000003, "play": 5, "is_self_view": False},
           {"aid": 8, "bvid": "BV1eeeeeeeee", "title": "仅自己可见", "description": "", "pic": "//i0.hdslb.com/bfs/archive/e.jpg",
            "length": "00:10", "created": 1700000008, "play": 0, "is_self_view": True}]
mode = {"uploads": "blocked"}


def page(items, pn, ps):
    return items[(pn - 1) * ps:pn * ps]


def fake_open(self, url, referer):
    u = urllib.parse.urlparse(url)
    q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
    calls.append((u.path, q, dict(self.cookies)))
    if u.netloc == "www.bilibili.com":
        self.cookies["buvid3"] = "fake-buvid"
        return b"<html></html>"
    if u.path == "/x/web-interface/nav":
        code = 0 if self.cookies.get("SESSDATA") == "good" else -101
        return json.dumps({"code": code, "data": {"wbi_img": {"img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                                                               "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png"}}}).encode()
    if u.path == "/x/polymer/web-space/seasons_series_list":
        return json.dumps({"code": 0, "data": {"items_lists": {
            "seasons_list": [{"meta": {"season_id": 2293257, "name": "合集·行万里路", "description": "",
                                       "cover": "https://i0.hdslb.com/bfs/templar/york-static/viedeo_material_default.png", "total": 3}}],
            "series_list": [{"meta": {"series_id": 789410, "name": "有问必答", "description": "答", "total": 1}}]}}}).encode()
    if u.path == "/x/polymer/web-space/seasons_archives_list":
        pn, ps = int(q["page_num"]), int(q["page_size"])
        return json.dumps({"code": 0, "data": {"archives": page(SEASON, pn, ps), "page": {"total": len(SEASON)}}}).encode()
    if u.path == "/x/series/archives":
        pn, ps = int(q["pn"]), int(q["ps"])
        return json.dumps({"code": 0, "data": {"archives": page(SERIES, pn, ps), "page": {"total": len(SERIES)}}}).encode()
    if u.path == "/x/space/wbi/arc/search":
        if "w_rid" not in q or "wts" not in q:
            raise AssertionError("upload list not signed")
        m = mode["uploads"]
        if m == "blocked":
            raise bilibili.Blocked("HTTP 412：/x/space/wbi/arc/search")
        if m == "risk":
            return json.dumps({"code": -352, "message": "风控校验失败"}).encode()
        if m == "expired":
            return json.dumps({"code": -101, "message": "账号未登录"}).encode()
        pn, ps = int(q["pn"]), int(q["ps"])
        return json.dumps({"code": 0, "data": {"list": {"vlist": page(UPLOADS, pn, ps)}, "page": {"count": len(UPLOADS)}}}).encode()
    if u.path == "/x/player/pagelist":
        m = mode.get("pagelist", "ok")
        if m == "blocked":
            raise bilibili.Blocked("HTTP 412：/x/player/pagelist")
        if m == "missing" and q["bvid"] == "BV1ccccccccc":
            return json.dumps({"code": -404, "message": "啥都木有"}).encode()
        n = sum(map(ord, q["bvid"]))
        return json.dumps({"code": 0, "data": [{"cid": n, "page": 1}, {"cid": n + 1, "page": 2}]}).encode()
    raise AssertionError(url)


bilibili.Client._open = fake_open
conn = store.connect(init=True)
def status(): return store.job_statuses(conn)["bilibili"]
os.makedirs(env.data / "secrets", exist_ok=True)
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.write_text("")

# wbi 签名：bilibili-API-collect 文档里的例子
mixin = "".join(("7cd084941338484aae1ad9425b84077c" + "4932caff0ff746eab6f01bf08b70ac45")[i] for i in bilibili.MIXIN)[:32]
signed = bilibili.sign({"foo": "114", "bar": "514", "zab": 1919810}, mixin, 1702204169)
ok(mixin == "ea1db124af3c7062474693fa704f4ff8" and signed["w_rid"] == "8f6f2b5b3d485fe1886cec6a0be8c5d4",
   f"wbi mixin key and w_rid match the documented example: {mixin} {signed['w_rid']}")
ok(bilibili._length("1:02:03") == 3723 and bilibili._length("01:40") == 100 and bilibili._length("") == 0, "duration text to seconds")

# 没填 UID：error，不调接口
r = bilibili.run(conn)
ok(r == bilibili.RETRY and status()["state"] == "error" and "UID" in status()["message"] and not calls, "no mid -> error, no calls")
config["bilibili"]["mid"] = "200000002"
json.dump(config, open(common.CONFIG_FILE, "w"))

# 不登录：合集和系列取到、存下；全部投稿被拦（412）→ need_login，不算出错；没配 cookie，合集取全就挪全量时间
calls.clear()
r = bilibili.run(conn)
v = {r["bvid"]: r for r in conn.execute("SELECT * FROM bilibili_videos").fetchall()}
c = {r["id"]: r for r in conn.execute("SELECT * FROM bilibili_collections").fetchall()}
ok(r is None and status()["state"] == "need_login" and "扫码" in status()["message"] and status()["collections"] == 2
   and status()["videos"] == 3, f"anonymous: collections stored, uploads need login: {status()}")
ok(c["ss2293257"]["videos"] == ["BV1aaaaaaaaa", "BV1bbbbbbbbb", "BV1ccccccccc"] and c["sr789410"]["videos"] == ["BV1bbbbbbbbb"]
   and c["ss2293257"]["kind"] == "season" and c["sr789410"]["description"] == "答", "collections in order, ss/sr ids, paged through")
ok(c["ss2293257"]["cover"] == "https://i0.hdslb.com/bfs/archive/BV1aaaaaaaaa.jpg" and c["sr789410"]["cover"].endswith("BV1bbbbbbbbb.jpg"),
   "default or missing collection cover -> first video's cover, https")
ok(v["BV1bbbbbbbbb"]["description"] == "系列里的简介" and v["BV1aaaaaaaaa"]["duration"] == 100 and v["BV1aaaaaaaaa"]["view_count"] == 7
   and v["BV1aaaaaaaaa"]["published_at"] == 1700000003, "videos from archives with description, duration, views, pubdate")
ok(int(store.kv_get(conn, "bilibili:last_full_list_at")) > 0 and calls[0][0] == "/x/polymer/web-space/seasons_series_list"
   and any(cl[0] == "/x/space/wbi/arc/search" and cl[2].get("buvid3") == "fake-buvid" for cl in calls),
   "no cookie configured: collections complete -> full list time moves; upload request carries buvid3")

# 登录了：全部投稿也取到，单独的投稿进来；投稿列表的简介不被合集里的空简介盖掉
SECRETS.write_text("BILIBILI_SESSDATA=good\n")
mode["uploads"] = "ok"
calls.clear()
t0 = int(store.kv_get(conn, "bilibili:last_full_list_at"))
r = bilibili.run(conn)
v = {r["bvid"]: r for r in conn.execute("SELECT * FROM bilibili_videos").fetchall()}
ok(r is None and status()["state"] == "ok" and status()["videos"] == 4 and "全部投稿 2 个（另有 1 个仅自己可见，不算）" in status()["message"],
   f"logged in: {status()['message']}")
ok("BV1eeeeeeeee" not in v and len([cl for cl in calls if cl[0] == "/x/space/wbi/arc/search"]) == 2,
   "self-view-only upload skipped; paging counts it so the list stops after page 2")
ok(v["BV1ddddddddd"]["duration"] == 3723 and v["BV1ddddddddd"]["cover"] == "https://i0.hdslb.com/bfs/archive/d.jpg"
   and v["BV1ddddddddd"]["view_count"] == 42 and v["BV1aaaaaaaaa"]["description"] == "越南一的简介",
   "upload-only video stored; upload description kept")
ok(all(cl[2].get("SESSDATA") == "good" for cl in calls if cl[0].startswith("/x/")), "every api call carries the login cookie")
calls.clear()
bilibili.run(conn)
ok(conn.execute("SELECT description FROM bilibili_videos WHERE bvid = 'BV1aaaaaaaaa'").fetchone()["description"] == "越南一的简介",
   "collection archives (no description) don't blank the description next round")

# cookie 失效：auth_invalid；带着 cookie 还被拦：error、全量时间不动
mode["uploads"] = "expired"
SECRETS.write_text("BILIBILI_SESSDATA=stale\n")
ok(bilibili.run(conn) == bilibili.RETRY and status()["state"] == "auth_invalid" and "扫码" in status()["message"], "expired cookie -> auth_invalid")
# 后台扫码登录存下的整套 cookie 优先于 凭证文件里那一个 SESSDATA，整套都带上
import creds
mode["uploads"] = "ok"
creds.put_session("bilibili", {"cookies": {"SESSDATA": "good", "bili_jct": "jct", "DedeUserID": "200000002"}, "refresh_token": "rt", "via": "qr"})
calls.clear()
r = bilibili.run(conn)
up = [c for c in calls if c[0] == "/x/space/wbi/arc/search"]
ok(r is None and status()["state"] == "ok" and up and up[0][2].get("bili_jct") == "jct" and up[0][2].get("SESSDATA") == "good",
   f"logged-in session from creds wins over stale file SESSDATA, whole cookie set sent: {status()}")
os.remove(creds.STORE)
SECRETS.write_text("BILIBILI_SESSDATA=good\n")
mode["uploads"] = "risk"
t1 = int(store.kv_get(conn, "bilibili:last_full_list_at"))
r = bilibili.run(conn)
ok(r == bilibili.RETRY and status()["state"] == "error" and "被拦" in status()["message"]
   and int(store.kv_get(conn, "bilibili:last_full_list_at")) == t1, f"blocked even with cookie -> error, full list time stays: {status()['message']}")
mode["uploads"] = "ok"
bilibili.run(conn)

# 第一 P 的 cid：还在的视频都取，不用登录 cookie；取过的不再取，取多久以前的都一样；单个取不到记下接着取别的；被拦这一轮停下
def cids(): return {r["bvid"]: r["cid"] for r in conn.execute("SELECT bvid, cid FROM bilibili_videos").fetchall()}
def cid_status(): return store.job_statuses(conn)["bilibili_cid"]
calls.clear()
mode["pagelist"] = "missing"
r = bilibili_cid.run(conn)
ok(r == bilibili_cid.RETRY and cid_status()["state"] == "error" and "1 个没取到" in cid_status()["message"]
   and cids()["BV1ccccccccc"] is None and cids()["BV1aaaaaaaaa"] == sum(map(ord, "BV1aaaaaaaaa")),
   f"one video missing -> others stored, error: {cid_status()['message']}")
ok(all(cl[0] == "/x/player/pagelist" and "SESSDATA" not in cl[2] for cl in calls), "pagelist only, no login cookie")
mode["pagelist"] = "ok"
calls.clear()
r = bilibili_cid.run(conn)
ok(r is None and cid_status()["state"] == "ok" and [cl[1]["bvid"] for cl in calls] == ["BV1ccccccccc"]
   and cid_status()["videos"] == 4, f"next round fetches only the missing one: {cid_status()['message']}")
conn.execute("UPDATE bilibili_videos SET cid_at = cid_at - 365 * 86400")
conn.commit()
calls.clear()
bilibili_cid.run(conn)
ok(not calls, "cid fetched once, never refetched however old")
conn.execute("UPDATE bilibili_videos SET cid = NULL, cid_at = NULL")
conn.commit()
mode["pagelist"] = "blocked"
calls.clear()
r = bilibili_cid.run(conn)
ok(r == bilibili_cid.RETRY and len(calls) == 1 and "被 B站拦了" in cid_status()["message"], "blocked -> stop this round")
mode["pagelist"] = "ok"
bilibili_cid.run(conn)

# API
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
SECRETS.write_text("BILIBILI_SESSDATA=good\nINFLUENCIAL_API_TOKEN=tok\n" + env.extra_schema("PROD_") + env.source_readonly())


def get(path):
    req = urllib.request.Request(base + path, headers={"Authorization": "Bearer tok"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


s, body = get("/v1/bilibili/random?n=10")
ok(s == 200 and len(body["items"]) == 4 and {"bvid", "title", "cover", "duration", "published_at", "url", "gone"} <= set(body["items"][0])
   and all(not i["gone"] for i in body["items"]), f"random gives current videos: {s}")
s, one = get("/v1/bilibili/videos/BV1bbbbbbbbb")
ok(s == 200 and one["url"] == "https://www.bilibili.com/video/BV1bbbbbbbbb" and [c["id"] for c in one["collections"]] == ["ss2293257", "sr789410"]
   and one["cid"] == sum(map(ord, "BV1bbbbbbbbb"))
   and one["collections"][0]["count"] == 3 and one["published_at"].endswith("Z")
   and one["collections"][0]["updated_at"] == "2023-11-14T22:13:23Z", f"video with its collections (updated = newest video): {s}")
ok(get("/v1/bilibili/videos/BV1nothere00")[0] == 404, "unknown video -> 404")
s, cols = get("/v1/bilibili/collections")
ok(s == 200 and [c["id"] for c in cols["items"]] == ["ss2293257", "sr789410"]
   and cols["items"][0]["url"] == "https://space.bilibili.com/200000002/lists/2293257?type=season", "collections in space order with urls")
s, col = get("/v1/bilibili/collections/ss2293257")
ok(s == 200 and [x["bvid"] for x in col["videos"]] == ["BV1aaaaaaaaa", "BV1bbbbbbbbb", "BV1ccccccccc"] and col["name"] == "合集·行万里路",
   "collection with its videos in order")
ok(get("/v1/bilibili/collections/ss1")[0] == 404, "unknown collection -> 404")

srv.shutdown()
conn.close()
env.finish()
