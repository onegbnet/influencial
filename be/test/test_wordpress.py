"""用假的 WordPress 接口测 wordpress.run 的几种情况，和 inhouse 的内网取数（起一个本机的小服务），不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_wordpress.py"""

import itertools, json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["wordpress"].update({"base": "", "sites": ["", "diary", "notes"]})


def write_config():
    json.dump(config, open(common.CONFIG_FILE, "w"))


write_config()
import inhouse, store, wordpress
# 几轮在同一秒里就跑完了，没了靠时间先后判断，给一个每次都往前走的时钟。
wordpress.now = itertools.count(1_800_000_000, 10).__next__

# inhouse：带对外的主机名和 X-Forwarded-Proto，不跟跳转
seen = []


class Backend(BaseHTTPRequestHandler):
    def do_GET(self):
        seen.append((self.path, self.headers.get("Host"), self.headers.get("X-Forwarded-Proto")))
        if self.path.startswith("/moved"):
            self.send_response(302)
            self.send_header("Location", "https://wp.example.org/login")
            self.end_headers()
            return
        body = b"<html>not json</html>" if self.path.startswith("/html") else json.dumps({"ok": True}).encode()
        self.send_response(410 if self.path.startswith("/gone") else 200)
        self.send_header("X-WP-TotalPages", "3")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
threading.Thread(target=srv.serve_forever, daemon=True).start()
ok(not inhouse.configured("wordpress"), "empty base -> not configured")
config["wordpress"]["base"] = f"http://127.0.0.1:{srv.server_address[1]}/"
write_config()
d, h = inhouse.get_json("wordpress", "/wp-json/", {"_fields": "name", "page": 2})
ok(d == {"ok": True} and h["x-wp-totalpages"] == "3" and seen[-1] == ("/wp-json/?_fields=name&page=2", "wp.example.org", "https"),
   f"internal request carries the public host and X-Forwarded-Proto: {seen[-1]}")


def fails(path):
    try:
        inhouse.get_json("wordpress", path)
    except inhouse.FetchError as e:
        return e.status, str(e)
    return "no error", ""


ok(fails("/moved")[0] == 302 and "wp.example.org/login" in fails("/moved")[1] and len([s for s in seen if s[0] == "/moved"]) == 2,
   f"redirect is not followed, reported with its target: {fails('/moved')}")
ok(fails("/gone")[0] == 410 and fails("/html")[0] is None and "不是 JSON" in fails("/html")[1], "410 keeps its status; non-JSON is an error")
srv.shutdown()
config["wordpress"]["base"] = "http://127.0.0.1:1"
write_config()
ok(fails("/x")[0] is None and "连不上" in fails("/x")[1], "connection refused -> FetchError without status")


# 假的 WordPress：每个站点的文章、页面、分类、标签、媒体
def post(i, kind="post", modified="2024-01-24T09:32:35", date="2024-01-24T09:32:35", cats=(1,), tags=()):
    p = {"id": i, "date_gmt": date, "modified_gmt": modified, "slug": f"p{i}", "type": kind, "link": f"https://wp.example.org/diary/it/{i}",
         "title": {"rendered": f"标题{i}"}, "content": {"rendered": f"<p>正文{i} {modified}</p>", "protected": False},
         "excerpt": {"rendered": f"<p>摘要{i}</p>", "protected": False}, "featured_media": 50 if i == 11 else 0}
    if kind == "post":
        p.update({"sticky": i == 11, "format": "standard", "categories": list(cats), "tags": list(tags)})
    return p


def media(i, name, post_id, site_no=3, image=True):
    base = f"https://wp.example.org/diary/wp-content/uploads/sites/{site_no}/2017/04/"
    details = {"width": 800, "height": 600, "file": f"2017/04/{name}", "sizes": {
        "medium": {"file": "m-" + name, "width": 216, "height": 300, "source_url": base + "m-" + name},
        "full": {"file": name, "width": 800, "height": 600, "source_url": base + name}}} if image else {}
    return {"id": i, "date_gmt": "2017-04-12T01:00:00", "modified_gmt": "2017-04-12T01:00:00", "slug": name, "title": {"rendered": f"图{i}"},
            "alt_text": f"说明{i}" if image else "", "mime_type": "image/png" if image else "application/pdf", "post": post_id,
            "source_url": base + name, "media_details": details}


wp = {
    "": {"name": "示例的世界", "description": "基于NOTEPAD技术构建", "posts": [], "pages": [post(2, "page", date="2016-09-21T00:00:00")],
         "categories": [], "tags": [], "media": []},
    "diary": {"name": "示例博客", "description": "Eat, Nap, Play",
              "posts": [post(11, cats=(1, 2), tags=(7,)), post(12, date="2004-06-27T04:00:00"), post(13), post(14), post(15)], "pages": [],
              "categories": [{"id": 1, "name": "计算设备、软件与 Internet", "slug": "it", "parent": 0, "count": 5, "taxonomy": "category"},
                             {"id": 2, "name": "生活见闻", "slug": "life", "parent": 0, "count": 1, "taxonomy": "category"}],
              "tags": [{"id": 7, "name": "存储", "slug": "storage", "count": 1, "taxonomy": "post_tag"}],
              "media": [media(50, "a.png", 11), media(51, "b.pdf", 0, image=False),
                        {**media(52, "c.png", 0), "source_url": "https://elsewhere.example/c.png"}]},
    "notes": {"deleted": True, "name": "随笔", "description": "", "posts": [post(21)], "pages": [], "categories": [], "tags": [], "media": []},
}
broken = set()
calls = []


def fake_get_json(section, path, params=None):
    params = dict(params or {})
    calls.append((path, params))
    prefix, _, route = path.partition("/wp-json")
    site = prefix.strip("/")
    if site in broken:
        raise inhouse.FetchError(f"连不上：{path}（timed out）")
    s = wp[site]
    if s.get("deleted"):
        raise inhouse.FetchError(f"HTTP 410：{path}", 410)
    if route == "/":
        return {"name": s["name"], "description": s["description"], "url": f"https://wp.example.org/{site}", "home": f"https://wp.example.org/{site}".rstrip("/"),
                "gmt_offset": 8, "timezone_string": "Asia/Shanghai"}, {}
    items = s[route.rsplit("/", 1)[-1]]
    if "include" in params:
        want = {int(x) for x in params["include"].split(",")}
        items = [x for x in items if x["id"] in want]
    per, page = int(params["per_page"]), int(params["page"])
    pages = -(-len(items) // per)
    if page > max(pages, 1):
        raise inhouse.FetchError(f"HTTP 400：{path}", 400)
    out = items[(page - 1) * per:page * per]
    if "_fields" in params:
        keep = params["_fields"].split(",")
        out = [{k: v for k, v in x.items() if k in keep} for x in out]
    return json.loads(json.dumps(out)), {"x-wp-total": str(len(items)), "x-wp-totalpages": str(pages)}


inhouse.get_json = fake_get_json
conn = store.connect(init=True)
def status(): return store.job_statuses(conn)["wordpress"]
def included(): return [c[1]["include"] for c in calls if "include" in c[1]]
def rows(): return {(r["site"], r["id"]): r for r in conn.execute("SELECT * FROM wordpress_posts").fetchall()}
def since(): return int(store.kv_get(conn, "wordpress:last_full_list_at", "0"))
def live(): return sorted((s, i) for (s, i), r in rows().items() if r["last_seen_at"] >= since())

# 1 还没接上：base 空着就不取，也不算出错
config["wordpress"]["base"] = ""
write_config()
r = wordpress.run(conn)
ok(r is None and status()["state"] == "ok" and "还没接上" in status()["message"] and not calls, f"not configured: {status()['message']}")

# 2 第一轮：各站点的文章、页面、分类、标签、媒体都存下，标了已删除的站点跳过；翻页、按号分批取
config["wordpress"]["base"] = "http://wp"
write_config()
wordpress.PER_PAGE = 2
r = wordpress.run(conn)
st = status()
ok(r is None and st["state"] == "ok" and (st["posts"], st["pages"], st["media"]) == (5, 1, 2), f"first run: {st['message']}")
ok("/notes 不可用" in st["message"] and "全量重取" in st["message"] and "本轮取正文 6 篇" in st["message"], "deleted site skipped and named; first run is a full fetch")
ok(live() == [("", 2), ("diary", 11), ("diary", 12), ("diary", 13), ("diary", 14), ("diary", 15)], f"published posts and pages stored: {live()}")
x = rows()[("diary", 11)]
ok(x["kind"] == "post" and x["title"] == "标题11" and x["content"].startswith("<p>正文11") and x["excerpt"] == "<p>摘要11</p>"
   and x["categories"] == [1, 2] and x["tags"] == [7] and x["featured_media"] == 50 and x["sticky"] is True and x["format"] == "standard"
   and x["link"].endswith("/diary/it/11") and "content" not in x["raw"] and x["raw"]["slug"] == "p11", f"post fields: {x['title']} {x['categories']}")
ok(rows()[("diary", 12)]["published_at"] == 1088308800 and rows()[("", 2)]["kind"] == "page" and rows()[("", 2)]["categories"] == [],
   "GMT time parsed as UTC; page has no terms")
ok(sorted(included()) == ["11,12", "13,14", "15", "2"] and all("content" not in c[1].get("_fields", "content") for c in calls if "include" not in c[1]),
   f"content fetched by id in batches, lists never ask for content: {included()}")
sites = {r["site"]: r for r in conn.execute("SELECT * FROM wordpress_sites").fetchall()}
ok(set(sites) == {"", "diary"} and sites["diary"]["name"] == "示例博客" and sites["diary"]["description"] == "Eat, Nap, Play"
   and sites[""]["url"] == "https://wp.example.org", f"sites: {sorted(sites)}")
terms = {(r["taxonomy"], r["id"]): r for r in conn.execute("SELECT * FROM wordpress_terms").fetchall()}
ok(set(terms) == {("category", 1), ("category", 2), ("post_tag", 7)} and terms[("category", 1)]["slug"] == "it" and terms[("post_tag", 7)]["parent"] == 0,
   "categories and tags stored")
m = {r["id"]: r for r in conn.execute("SELECT * FROM wordpress_media").fetchall()}
ok(set(m) == {50, 51} and m[50]["path"] == "/wp-content/uploads/sites/3/2017/04/a.png" and (m[50]["width"], m[50]["height"], m[50]["post"]) == (800, 600, 11)
   and m[50]["sizes"] == {"medium": {"path": "/wp-content/uploads/sites/3/2017/04/m-a.png", "width": 216, "height": 300}} and m[50]["alt"] == "说明50",
   f"media path without the site prefix, sizes without full: {m[50]['path']}")
ok(m[51]["mime"] == "application/pdf" and (m[51]["width"], m[51]["sizes"]) == (0, {}) and 52 not in m, "non-image has no size; file outside uploads skipped")

# 3 没变：不取正文，只把 last_seen_at 往前推
calls.clear()
before = rows()[("diary", 11)]["last_seen_at"]
r = wordpress.run(conn)
ok(r is None and included() == [] and rows()[("diary", 11)]["last_seen_at"] > before and len(live()) == 6 and "本轮取正文 0 篇" in status()["message"],
   f"unchanged: no content fetched: {status()['message']}")

# 4 改了一篇：只重取它
calls.clear()
wp["diary"]["posts"][2] = post(13, modified="2024-02-01T00:00:00")
wordpress.run(conn)
ok(included() == ["13"] and "2024-02-01" in rows()[("diary", 13)]["content"] and rows()[("diary", 13)]["modified"] == "2024-02-01T00:00:00"
   and rows()[("diary", 13)]["modified_at"] == 1706745600, f"edited post refetched alone: {included()}")

# 5 撤回一篇、新发一篇
wp["diary"]["posts"] = [p for p in wp["diary"]["posts"] if p["id"] != 14] + [post(16)]
wordpress.run(conn)
ok(("diary", 14) not in live() and ("diary", 16) in live() and ("diary", 14) in rows() and status()["posts"] == 5,
   f"unpublished post is gone (row kept), new one stored: {live()}")

# 6 有站点连不上：记 error、过一会儿重试，不把没拿到的当成撤了；前面取到的站点照存
wp[""]["pages"].append(post(3, "page"))
broken.add("diary")
mark = since()
r = wordpress.run(conn)
ok(r == wordpress.RETRY and status()["state"] == "error" and "/diary 没取全" in status()["message"] and since() == mark,
   f"site unreachable: {status()['message']}")
ok(("diary", 11) in live() and ("", 3) in rows(), "nothing marked gone on a failed run; earlier site saved")
broken.clear()
r = wordpress.run(conn)
ok(r is None and status()["state"] == "ok" and status()["pages"] == 2 and status().get("last_ok") == status()["at"], f"recovers: {status()['message']}")

# 7 全量重取：正文变了但修改时间没变（比如只改了表格）要靠它
wp["diary"]["posts"][0]["content"]["rendered"] = "<p>表格改了</p>"
calls.clear()
wordpress.run(conn)
ok(included() == [] and "表格改了" not in rows()[("diary", 11)]["content"], "content change without a new modified time is not noticed between refreshes")
config["wordpress"]["refresh_seconds"] = 0
write_config()
wordpress.run(conn)
ok(rows()[("diary", 11)]["content"] == "<p>表格改了</p>" and "全量重取" in status()["message"] and len(included()) > 0, "full refresh refetches everything")
config["wordpress"]["refresh_seconds"] = 86400
write_config()

# 8 站点后来被标成已删除：它的内容都算没了；恢复了又回来
wp["diary"]["deleted"] = True
wordpress.run(conn)
gone_sites = [r["site"] for r in conn.execute("SELECT site FROM wordpress_sites WHERE last_seen_at < %s", (since(),)).fetchall()]
ok(live() == [("", 2), ("", 3)] and gone_sites == ["diary"] and status()["state"] == "ok" and "/diary、/notes 不可用" in status()["message"],
   f"site deleted later: its posts are gone: {status()['message']}")
del wp["diary"]["deleted"]
wordpress.run(conn)
ok(("diary", 11) in live() and status()["posts"] == 5, "site restored: posts are back")

# 9 接口给的东西不对：记 error，不崩
wp[""]["pages"][0]["date_gmt"] = "不是时间"
wp[""]["pages"][0]["modified_gmt"] = "2025-01-01T00:00:00"
r = wordpress.run(conn)
ok(r == wordpress.RETRY and status()["state"] == "error" and "认不出来" in status()["message"], f"malformed item: {status()['message']}")

# 状态接口里的条数（接口进程只读数据源库）
import api, urllib.request
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.parent.mkdir(exist_ok=True)
SECRETS.write_text("INFLUENCIAL_API_TOKEN=tok\n" + env.extra_schema("PROD_") + env.source_readonly())
srv = api.start(port=0)
with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/v1/status", headers={"Authorization": "Bearer tok"}), timeout=10) as resp:
    st = json.loads(resp.read())
ok(st["wordpress"] == {"posts": 5, "pages": 2, "sites": 2, "shown": 0} and st["jobs"]["wordpress"]["state"] == "error", f"status has wordpress counts: {st['wordpress']}")
srv.shutdown()

conn.close()
env.finish()
