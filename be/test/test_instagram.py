"""用假的 Instagram 接口测 instagram.run（抓取、轮播、视频封面、下图、没了的帖子）、instagram_login.run（令牌刷新和各种失败）和
/v1/instagram 的接口，不联网（数据库用 PG 测试库）。用法：python3 be/test/test_instagram.py"""

import json, os, struct, sys, urllib.error, urllib.request, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
json.dump(json.load(open(APP / "config.example.json")), open(common.CONFIG_FILE, "w"))
import api, creds, instagram, instagram_login, store
instagram.PAUSE = 0
instagram.PER_PAGE = 2

conn = store.connect(init=True)
os.makedirs(env.data / "secrets", exist_ok=True)
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.write_text("")


def png(w, h):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")


def jpg(w, h):
    return b"\xff\xd8\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 3) + b"\x00" * 20


ok(instagram.image_size(png(640, 480)) == ("image/png", 640, 480) and instagram.image_size(jpg(1080, 1350)) == ("image/jpeg", 1080, 1350)
   and instagram.image_size(b"???")[1:] == (None, None), "image sizes")
ok(instagram.shortcode("https://www.instagram.com/p/Cabc_123-xY/") == "Cabc_123-xY"
   and instagram.shortcode("https://www.instagram.com/reel/DEF456ghi78/") == "DEF456ghi78" and instagram.shortcode("x") == "", "shortcode")
ok(instagram._unix("2024-03-19T12:00:00+0000") == 1710849600, "timestamp to unix")

POSTS = [
    {"id": "m1", "media_type": "IMAGE", "media_url": "https://cdn/m1.jpg", "caption": "one", "permalink": "https://www.instagram.com/p/AAAAAAAAAAA/",
     "timestamp": "2024-03-19T12:00:00+0000"},
    {"id": "m2", "media_type": "VIDEO", "media_url": "https://cdn/m2.mp4", "thumbnail_url": "https://cdn/m2t.jpg", "permalink": "https://www.instagram.com/reel/BBBBBBBBBBB/",
     "timestamp": "2024-03-20T12:00:00+0000"},
    {"id": "m3", "media_type": "CAROUSEL_ALBUM", "media_url": "https://cdn/m3a.jpg", "caption": "three", "permalink": "https://www.instagram.com/p/CCCCCCCCCCC/",
     "timestamp": "2024-03-21T12:00:00+0000",
     "children": {"data": [{"id": "m3a", "media_type": "IMAGE", "media_url": "https://cdn/m3a.jpg"},
                           {"id": "m3b", "media_type": "VIDEO", "media_url": "https://cdn/m3b.mp4", "thumbnail_url": "https://cdn/m3bt.jpg"}]}},
]
IMAGES = {"https://cdn/m1.jpg": jpg(1080, 1350), "https://cdn/m2t.jpg": jpg(640, 640), "https://cdn/m3a.jpg": png(1080, 1080), "https://cdn/m3bt.jpg": jpg(720, 900)}
calls, fail = [], {}


def fake_get_json(url):
    calls.append(url)
    if "bad" in fail:
        raise instagram.AuthError("HTTP 400 code 190：Invalid OAuth access token")
    if "down" in fail:
        raise instagram.FetchError("连不上（假的）")
    if "graph.facebook.com" in url:
        return fake_fb(url)
    if "me/media" in url:
        assert "access_token=IGtok1" in url, url
        return {"data": POSTS[:2], "paging": {"next": "https://graph.instagram.com/next?access_token=IGtok1&after=2"}}
    if "/next" in url:
        return {"data": POSTS[2:]}
    if "refresh_access_token" in url:
        return {"access_token": "IGtok2", "token_type": "bearer", "expires_in": 5184000}
    if "/me?" in url:
        return {"user_id": "1784", "username": "owner"}
    raise AssertionError(url)


FB = {"accounts": [{"id": "17841400000000001", "username": "owner"}]}


def fake_fb(url):
    assert "access_token=EAAsys" in url, url
    if "me/assigned_instagram_accounts" in url:
        return {"data": FB["accounts"]}
    if "me/accounts" in url:
        return {"data": []}
    if "/17841400000000001/media" in url:
        return {"data": POSTS[:2], "paging": {"next": "https://graph.facebook.com/next?access_token=EAAsys&after=2"}}
    if "/next" in url:
        return {"data": POSTS[2:]}
    raise AssertionError(url)


def fake_download(url):
    if url in fail.get("img", ()):
        raise instagram.FetchError("图 HTTP 403")
    return IMAGES[url]


instagram.get_json = fake_get_json
instagram_login.get_json = fake_get_json
instagram.download = fake_download
def status(job="instagram"): return store.job_statuses(conn)[job]


# 没令牌
r = instagram.run(conn)
ok(r == instagram.RETRY and status()["state"] == "no_secret" and not calls, "no token -> no_secret")
ok(instagram_login.run(conn) is None and status("instagram_login")["state"] == "no_secret", "login job: no token -> no_secret")

# 粘贴令牌（在后台）：两个任务都要马上重跑
jobs = creds.set_value("instagram-token", ' "IGtok1" ')
ok(jobs == ("instagram", "instagram_login") and creds.value_info("instagram-token")["value"] == "IGtok1", "paste stores the cleaned token")
ok("IGtok1" not in json.dumps(creds.info()), "info() never has the value")

# 抓取：翻两页、轮播、视频只存封面、图下载
r = instagram.run(conn)
rows = {x["id"]: x for x in conn.execute("SELECT * FROM instagram_media").fetchall()}
files = {x["id"]: x for x in conn.execute("SELECT id, mime, width, height FROM instagram_files").fetchall()}
ok(r is None and status()["state"] == "ok" and status()["posts"] == 3 and set(rows) == {"m1", "m2", "m3"}, f"3 posts: {status()['message']}")
ok(set(files) == {"m1", "m2", "m3", "m3a", "m3b"} and files["m1"]["width"] == 1080 and files["m3"]["mime"] == "image/png" and files["m2"]["width"] == 640,
   f"images stored (video = thumbnail): {sorted(files)}")
ok(rows["m3"]["children"] == [{"id": "m3a", "media": "IMAGE"}, {"id": "m3b", "media": "VIDEO"}] and rows["m2"]["shortcode"] == "BBBBBBBBBBB"
   and "media_url" not in json.dumps(rows["m3"]["raw"]) and rows["m1"]["posted_at"] == 1710849600, "children, shortcode, raw without expiring urls")
ok(all("IGtok1" not in status()["message"] for _ in [0]), "no token in the status")

# 第二轮：图已经有了，不重下
dl = []
instagram.download = lambda u: dl.append(u) or fake_download(u)
instagram.run(conn)
ok(not dl, "second run downloads nothing")

# 图下不下来：元数据照存、报 error、重试
conn.execute("DELETE FROM instagram_files WHERE id = 'm1'")
conn.commit()
fail["img"] = {"https://cdn/m1.jpg"}
r = instagram.run(conn)
ok(r == instagram.RETRY and status()["state"] == "error" and "没下成" in status()["message"], f"image failure -> error: {status()['message']}")
fail.clear()
instagram.run(conn)
ok(status()["state"] == "ok" and conn.execute("SELECT 1 FROM instagram_files WHERE id = 'm1'").fetchone(), "recovers")

# 令牌被拒 / 连不上
fail["bad"] = 1
ok(instagram.run(conn) == instagram.RETRY and status()["state"] == "auth_invalid", "bad token -> auth_invalid")
fail.clear(); fail["down"] = 1
ok(instagram.run(conn) == instagram.RETRY and status()["state"] == "error" and store.kv_get(conn, "instagram:last_full_list_at"), "down -> error")
fail.clear()

# 令牌刷新：刚粘贴（不满 24 小时）不刷新、只验证
calls.clear()
ok(instagram_login.run(conn) is None and status("instagram_login")["state"] == "ok" and "没刷新" in status("instagram_login")["message"]
   and not any("refresh_access_token" in c for c in calls) and "@owner" in status("instagram_login")["message"], f"too new: {status('instagram_login')['message']}")
# 满 24 小时：刷新、存新令牌和到期时间
d = json.loads(creds.STORE.read_text())
d["values"]["instagram-token"]["set_at"] -= 2 * 86400
creds.STORE.write_text(json.dumps(d))
calls.clear()
ok(instagram_login.run(conn) is None and creds.value_info("instagram-token")["value"] == "IGtok2" and status("instagram_login")["state"] == "ok"
   and creds.value_info("instagram-token")["expires_at"] > common.now() + 59 * 86400 and "tok" not in status("instagram_login")["message"],
   f"refreshed: {status('instagram_login')['message']}")
ok(creds.info()["instagram-token"].get("expires_at") and creds.info()["instagram-token"]["via"] == "paste", "info has the expiry")
# 刷新失败：令牌还远没到期是 error，快到期是 need_login；被拒是 auth_invalid
d = json.loads(creds.STORE.read_text())
d["values"]["instagram-token"]["refreshed_at"] -= 2 * 86400
creds.STORE.write_text(json.dumps(d))
def flaky(url):
    if "refresh_access_token" in url:
        raise instagram.FetchError("HTTP 500 假的")
    return fake_get_json(url)
fail.clear()
instagram_login.get_json = flaky
ok(instagram_login.run(conn) == instagram_login.RETRY and status("instagram_login")["state"] == "error", "refresh failed, far from expiry -> error")
d = json.loads(creds.STORE.read_text())
d["values"]["instagram-token"]["expires_at"] = common.now() + 3 * 86400
creds.STORE.write_text(json.dumps(d))
ok(instagram_login.run(conn) == instagram_login.RETRY and status("instagram_login")["state"] == "need_login", "refresh failed, near expiry -> need_login")
instagram_login.get_json = fake_get_json
fail["bad"] = 1
ok(instagram_login.run(conn) is None and status("instagram_login")["state"] == "auth_invalid", "rejected -> auth_invalid")
fail.clear()

# 商务后台系统用户的令牌（EAA 开头，走 graph.facebook.com）：找到分配的账号、读它的 media；不刷新，只验证
ok(instagram.uses_instagram_login("IGAAx") and not instagram.uses_instagram_login("EAAsys"), "token kinds by prefix")
creds.set_value("instagram-token", "EAAsys")
calls.clear()
r = instagram.run(conn)
ok(r is None and status()["state"] == "ok" and status()["posts"] == 3 and any("assigned_instagram_accounts" in c for c in calls)
   and any("/17841400000000001/media" in c for c in calls) and not any("graph.instagram.com" in c for c in calls), f"system user token crawl: {status()['message']}")
calls.clear()
ok(instagram_login.run(conn) is None and status("instagram_login")["state"] == "ok" and "@owner" in status("instagram_login")["message"]
   and "不能自动刷新" in status("instagram_login")["message"] and not any("refresh_access_token" in c for c in calls)
   and creds.value_info("instagram-token")["value"] == "EAAsys" and "EAAsys" not in status("instagram_login")["message"], f"system user login: {status('instagram_login')['message']}")
FB["accounts"] = []
ok(instagram.run(conn) == instagram.RETRY and status()["state"] == "error" and "分配" in status()["message"], f"no account assigned: {status()['message']}")
FB["accounts"] = [{"id": "17841400000000001", "username": "owner"}, {"id": "17841400000000002", "username": "other"}]
ok(instagram.run(conn) == instagram.RETRY and "instagram.username" in status()["message"], "two accounts, none picked -> error")
json.dump({**json.load(open(common.CONFIG_FILE)), "instagram": {"every_seconds": 86400, "username": "@Owner"}}, open(common.CONFIG_FILE, "w"))
ok(instagram.run(conn) is None and status()["state"] == "ok", "username in config.json picks one (case and @ ignored)")
json.dump({**json.load(open(common.CONFIG_FILE)), "instagram": {"every_seconds": 86400, "username": ""}}, open(common.CONFIG_FILE, "w"))
FB["accounts"] = [{"id": "17841400000000001", "username": "owner"}]
creds.set_value("instagram-token", "IGtok1")

# API
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
SECRETS.write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + env.extra_schema("PROD_") + env.source_readonly())


def req(path, token="tok", raw=False):
    r = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, (resp.read() if raw else json.loads(resp.read())), resp.headers.get("Content-Type")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), None


s, body, _ = req("/v1/instagram/posts?limit=2")
ok(s == 200 and [i["shortcode"] for i in body["items"]] == ["CCCCCCCCCCC", "BBBBBBBBBBB"] and body["total"] == 3 and body["next_cursor"], f"posts newest first, paged: {s}")
s, body2, _ = req("/v1/instagram/posts?limit=2&cursor=" + body["next_cursor"])
ok([i["shortcode"] for i in body2["items"]] == ["AAAAAAAAAAA"] and body2["next_cursor"] is None, "second page")
s, one, _ = req("/v1/instagram/posts/CCCCCCCCCCC")
ok(s == 200 and one["media"] == "carousel" and [i["id"] for i in one["images"]] == ["m3a", "m3b"] and one["images"][1]["media"] == "video"
   and one["images"][0]["width"] == 1080 and one["cover"]["id"] == "m3" and one["url"].endswith("/CCCCCCCCCCC/") and one["gone"] is False, f"carousel: {one}")
s, vid, _ = req("/v1/instagram/posts/BBBBBBBBBBB")
ok(vid["media"] == "video" and [i["id"] for i in vid["images"]] == ["m2"] and vid["images"][0]["media"] == "video", "video: cover only")
ok(req("/v1/instagram/posts/ZZZZZZZZZZZ")[0] == 404, "unknown shortcode -> 404")
s, rnd, _ = req("/v1/instagram/random?n=5&media=photo")
ok(s == 200 and [i["shortcode"] for i in rnd["items"]] == ["AAAAAAAAAAA"] and req("/v1/instagram/random?media=x")[0] == 400, "random by media")
s, data, ctype = req("/v1/instagram/images/m1", raw=True)
ok(s == 200 and ctype == "image/jpeg" and data == IMAGES["https://cdn/m1.jpg"], "image bytes")
s, data, ctype = req("/v1/instagram/images/m3a", raw=True)
ok(s == 200 and ctype == "image/png", "carousel child image")
ok(req("/v1/instagram/images/nope")[0] == 404, "unknown image -> 404")
ok(req("/v1/status")[1]["instagram"] == {"posts": 3}, "status has the count")

# 帖子删了（下一轮列表里没有）：不给图、不在列表里，gone 标出来
POSTS.pop(0)
instagram.get_json = lambda url: ({"data": POSTS} if "me/media" in url else fake_get_json(url))
conn.execute("UPDATE instagram_media SET last_seen_at = last_seen_at - 5")
conn.commit()
instagram.run(conn)
s, body, _ = req("/v1/instagram/posts")
ok([i["shortcode"] for i in body["items"]] == ["CCCCCCCCCCC", "BBBBBBBBBBB"] and body["total"] == 2, "deleted post leaves the list")
ok(req("/v1/instagram/images/m1", raw=True)[0] == 404 and req("/v1/instagram/posts/AAAAAAAAAAA")[1]["gone"] is True, "gone: no image, flagged")

srv.shutdown()
conn.close()
env.finish()
