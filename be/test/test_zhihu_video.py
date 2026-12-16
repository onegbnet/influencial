"""用假的知乎网页接口测 zhihu_video.run：没有 cookie、正常取到封面、视频没了、认不出封面、cookie 失效、被风控拦，
再测首页用的条目（items.py 的 zhihu.zvideo），不联网（数据库用 PG 测试库）。用法：python3 be/test/test_zhihu_video.py"""

import json, os, sys, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["videos"]["on_site"] = True
json.dump(config, open(common.CONFIG_FILE, "w"))
import api, store, zhihu_video
zhihu_video.PAUSE = 0

calls = []
mode = {}
GOOD = {"id": "111", "title": "视频一", "image_url": "http://pic1.zhimg.com/v2-aaa.jpg",
        "video": {"duration": 61.6, "width": 1920, "height": 1080}}


def fake_open(url, headers):
    token = url.rsplit("/", 1)[1]
    calls.append((token, headers))
    if mode.get("auth"):
        return 401, json.dumps({"error": {"code": 100, "message": "请先登录", "need_login": True}}).encode()
    if mode.get("blocked"):
        return 403, json.dumps({"error": {"code": 40352, "message": "系统监测到您的网络环境存在异常"}}).encode()
    if token == "111":
        return 200, json.dumps(GOOD if not mode.get("shape") else {"id": "111", "pic": "x"}).encode()
    if token == "222":
        return 404, json.dumps({"error": {"code": 404, "message": "资源不存在"}}).encode()
    if token == "333":
        return 200, json.dumps({"id": "333", "video": {"thumbnail": "https://pic2.zhimg.com/v2-ccc.jpg", "duration": 5}}).encode()
    raise AssertionError(token)


zhihu_video._open = fake_open
conn = store.connect(init=True)
def status(): return store.job_statuses(conn)["zhihu_video"]
os.makedirs(env.data / "secrets", exist_ok=True)
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.write_text("")

# 知乎任务的列表：三条视频在最近一次全量列表里，一条已经不在了（不取），一条回答（不管）
t = common.now()
for cid, ctype, seen, created in [("zvideo:111", "zvideo", t, 3), ("zvideo:222", "zvideo", t, 2), ("zvideo:333", "zvideo", t, 1),
                                  ("zvideo:444", "zvideo", t - 100, 4), ("answer:9", "answer", t, 5)]:
    conn.execute("INSERT INTO zhihu_contents (id, url, content_type, title, summary, created_at, like_count, comment_count,"
                 " favorite_count, first_seen_at, last_seen_at) VALUES (%s, %s, %s, '', '', %s, 0, 0, 0, %s, %s)",
                 (cid, f"https://www.zhihu.com/{ctype}/{cid.split(':')[1]}", ctype, created, seen, seen))
store.kv_set(conn, "zhihu:last_full_list_at", t)
conn.commit()

# 没有 cookie：不请求，过一会儿再看凭证文件
r = zhihu_video.run(conn)
ok(r == zhihu_video.SECRET_RECHECK and status()["state"] == "no_secret" and not calls, "no cookie -> no_secret, no requests")

# 正常：带 z_c0，按新到旧取，404 的算没了，封面换成 https，时长取整
SECRETS.write_text("ZHIHU_Z_C0=zc\n")
r = zhihu_video.run(conn)
rows = {x["id"]: x for x in conn.execute("SELECT * FROM zhihu_videos").fetchall()}
ok(r is None and status()["state"] == "ok" and status()["videos"] == 2 and "1 条知乎说没有" in status()["message"],
   f"ok with one missing: {status()['message']}")
ok([c[0] for c in calls] == ["111", "222", "333"] and all(c[1]["Cookie"] == "z_c0=zc" for c in calls)
   and calls[0][1]["Referer"] == "https://www.zhihu.com/zvideo/111", "only listed videos, newest first, cookie and referer sent")
ok(rows["zvideo:111"]["cover"] == "https://pic1.zhimg.com/v2-aaa.jpg" and rows["zvideo:111"]["duration"] == 62
   and (rows["zvideo:111"]["width"], rows["zvideo:111"]["height"]) == (1920, 1080), "cover https, duration rounded, size")
ok(rows["zvideo:333"]["cover"] == "https://pic2.zhimg.com/v2-ccc.jpg" and rows["zvideo:333"]["width"] == 0, "cover from video.thumbnail")

# 认不出封面：不存，报 error，旧的那份留着
mode["shape"] = 1
r = zhihu_video.run(conn)
ok(r == zhihu_video.RETRY and status()["state"] == "error" and "认不出封面" in status()["message"]
   and conn.execute("SELECT cover FROM zhihu_videos WHERE id = 'zvideo:111'").fetchone()["cover"].endswith("v2-aaa.jpg"),
   "unrecognized shape -> error, old row kept")
mode.clear()

# cookie 失效
mode["auth"] = 1
ok(zhihu_video.run(conn) == zhihu_video.RETRY and status()["state"] == "auth_invalid", "need_login -> auth_invalid")
mode.clear()

# 被风控拦：这一轮停下，不接着请求
mode["blocked"] = 1
calls.clear()
ok(zhihu_video.run(conn) == zhihu_video.RETRY and status()["state"] == "error" and "被知乎拦了" in status()["message"]
   and len(calls) == 1, "403 without need_login -> blocked, stop the round")
mode.clear()

ok(zhihu_video.run(conn) is None and status()["state"] == "ok", "recovers")
ok("zc" not in json.dumps(store.job_statuses(conn), ensure_ascii=False).replace("zhihu", ""), "status has no cookie value")

# 接口：只给在最近一次全量列表里、取到了封面的视频
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
SECRETS.write_text("ZHIHU_Z_C0=zc\nINFLUENCIAL_API_TOKEN=tok\n" + env.extra_schema("PROD_") + env.source_readonly())
def req(path):
    r = urllib.request.Request(base + path, headers={"Authorization": "Bearer tok"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())
conn.execute("INSERT INTO zhihu_videos (id, cover, width, height, duration, raw, fetched_at) VALUES"
             " ('zvideo:444', 'https://pic1.zhimg.com/v2-ddd.jpg', 0, 0, 1, '{}', 0)")
conn.commit()
# 首页影像栏知乎视频那一格的条目：只给取到了封面信息的；封面认得出知乎图床的 v2 文件才有图（测试数据里的文件名太短，认不出）
import items
items.CACHE_SECONDS = 0
zv = {i["id"].rsplit("/", 1)[1]: i for i in items.load(conn, None, "zhihu.zvideo")}
ok(set(zv) == {"111", "333"}, f"listed videos with covers only: {sorted(zv)}")
v = zv["111"]
ok(v["url"] == "/to/zhihu/zvideo/111" and v["published"].endswith("Z") and v["type"] == "Video" and "image" not in v,
   f"item fields: {v}")
conn.execute("UPDATE zhihu_videos SET cover = %s WHERE id = 'zvideo:111'", ("https://pic1.zhimg.com/v2-" + "a" * 32 + "_r.jpg",))
conn.commit()
v = next(i for i in items.load(conn, None, "zhihu.zvideo") if i["id"].endswith("/111"))
ok(v.get("image") == {"type": "Image", "url": "/img/zhihu/v2-" + "a" * 32 + "_720w.webp", "width": 1920, "height": 1080},
   "a zhimg v2 cover -> the 720w webp via the proxy, sized like the video")
srv.shutdown()

conn.close()
env.finish()
