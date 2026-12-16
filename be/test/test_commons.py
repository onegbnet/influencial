"""用本机起的假 Commons / Wikipedia 接口测 commons.run（上传列表翻页、globalusage 只留 Wikipedia 条目页、翻页续传的合并、没有引用记录的视频去各语言版本搜并核对、
搜过的不重搜、只给有页面在用的下缩略图、限流重试、出错整轮作废），再测首页用的条目（items.py 的 commons.file）和 /v1/commons/images。不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_commons.py"""

import json, os, re, sys, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

time.sleep = lambda s: None  # 限流重试、各步之间的停顿都不真等

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["commons"]["search_wikis"] = ["en", "zh"]


def write_config():
    json.dump(config, open(common.CONFIG_FILE, "w"))


write_config()
import api, commons, store
commons.PAUSE = 0
commons.SEARCH_PAUSE = 0
commons.BATCH = 2

# 上传的文件（名字是接口给的下划线写法）。pageid、使用情况、缩略图都在这里。
FILES = {
    "A.jpg": {"id": 11, "mime": "image/jpeg", "ts": "2026-01-03T00:00:00Z"},
    "B.jpg": {"id": 12, "mime": "image/jpeg", "ts": "2026-01-02T00:00:00Z"},
    "Aerial_view_hue.webm": {"id": 13, "mime": "video/webm", "ts": "2026-01-01T00:00:00Z"},
    "Lonely.webm": {"id": 14, "mime": "video/webm", "ts": "2025-12-01T00:00:00Z"},
    "On_ja.webm": {"id": 15, "mime": "video/webm", "ts": "2025-11-01T00:00:00Z"},
}
GU = {
    # A 的使用情况分两批翻页返回；里面混着 Commons 自己的页面、用户页、德语版条目
    "A.jpg": [[{"title": "Banteay Kdei", "wiki": "en.wikipedia.org", "url": "https://en.wikipedia.org/wiki/Banteay_Kdei", "ns": 0},
               {"title": "User:Someone", "wiki": "en.wikipedia.org", "url": "https://en.wikipedia.org/wiki/User:Someone", "ns": 2}],
              [{"title": "斑黛喀蒂寺", "wiki": "zh.wikipedia.org", "url": "https://zh.wikipedia.org/wiki/斑黛喀蒂寺", "ns": 0},
               {"title": "File:A.jpg", "wiki": "commons.wikimedia.org", "url": "https://commons.wikimedia.org/wiki/File:A.jpg", "ns": 6},
               {"title": "Banteay Kdei", "wiki": "de.wikipedia.org", "url": "https://de.wikipedia.org/wiki/Banteay_Kdei", "ns": 0}]],
    "On_ja.webm": [[{"title": "ビデオ", "wiki": "ja.wikipedia.org", "url": "https://ja.wikipedia.org/wiki/ビデオ", "ns": 0}]],
}
# 各语言版本的全文搜索：{(域名, 搜的写法): [页面]}；页面渲染出来的外链和图片
SEARCH = {
    ("zh.wikipedia.org", "Aerial_view_hue.webm"): ["顺化皇城"],
    ("zh.wikipedia.org", "Lonely.webm"): ["不相关"],
}
PARSE = {
    # 外链在信息框说明里（解析接口的 externallinks 里没有，只在渲染出来的 HTML 里），地址里的文件名带百分号编码和下划线
    ("zh.wikipedia.org", "顺化皇城"): {"text": '<div class="cap">航拍<a class="external text" href="https://commons.wikimedia.org/wiki/File:Aerial%5Fview_hue.webm?x=1">影像</a></div>', "images": []},
    ("zh.wikipedia.org", "直链"): {"text": '<a href="https://upload.wikimedia.org/wikipedia/commons/8/86/Direct_one.webm">视频</a> <a href="https://upload.wikimedia.org/wikipedia/commons/8/86/Other.webm">别的</a>', "images": []},
    ("zh.wikipedia.org", "嵌入"): {"text": "<p>no links</p>", "images": ["Embedded_one.webm"]},
    ("zh.wikipedia.org", "不相关"): {"text": '<a href="https://example.com/File:Lonely.webm">别的站</a> <!-- https://commons.wikimedia.org/wiki/File:Lonely.webm -->', "images": []},
}
state = {"fail": None, "rate": 0, "thumb_fail": False, "search_fail": False}
asked = []
PORT = [0]


class Fake(BaseHTTPRequestHandler):
    def _json(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        asked.append((u.path, q, self.headers.get("User-Agent")))
        if u.path.startswith("/thumb/"):
            if state["thumb_fail"]:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.end_headers()
            self.wfile.write(b"JPEG:" + u.path.encode())
            return
        if state["rate"] > 0:
            state["rate"] -= 1
            self.send_response(429)
            self.send_header("Retry-After", "1")
            self.end_headers()
            return
        if state["fail"] == "list" and q.get("list") == "allimages" and "aicontinue" in q:
            self.send_response(502)
            self.end_headers()
            return
        m = re.fullmatch(r"/([^/]+)/w/api\.php", u.path)
        if m:  # 各语言版本的 Wikipedia
            host = m.group(1)
            if q.get("list") == "search":
                if state["search_fail"]:
                    self.send_response(503)
                    self.end_headers()
                    return
                form = re.fullmatch(r'insource:"(.*)"', q["srsearch"]).group(1)
                return self._json({"query": {"search": [{"ns": 0, "title": t} for t in SEARCH.get((host, form), [])]}})
            if q.get("action") == "parse":
                p = PARSE.get((host, q["page"]))
                return self._json({"parse": {"title": q["page"], **p}} if p else {"error": {"code": "missingtitle"}})
        if u.path == "/w/api.php":  # Commons
            if q.get("list") == "allimages":
                assert q["aiuser"] == "ExampleUser", q
                names = list(FILES)
                if "aicontinue" not in q:
                    return self._json({"query": {"allimages": [{"name": n} for n in names[:2]]}, "continue": {"aicontinue": "x", "continue": "-||"}})
                return self._json({"query": {"allimages": [{"name": n} for n in names[2:]]}})
            titles = q["titles"].split("|")
            pages = []
            more = None
            for t in titles:
                name = t[5:].replace(" ", "_")
                f = FILES[name]
                batches = GU.get(name, [])
                k = int(q["gucontinue"]) if "gucontinue" in q else 0
                page = {"pageid": f["id"], "ns": 6, "title": t.replace("_", " ")}
                if "gucontinue" not in q:
                    page["imageinfo"] = [{"url": f"http://127.0.0.1:{PORT[0]}/orig/{name}", "mime": f["mime"], "timestamp": f["ts"],
                                          "thumburl": f"http://127.0.0.1:{PORT[0]}/thumb/{name}", "thumbwidth": 640, "thumbheight": 427}]
                if k < len(batches):
                    page["globalusage"] = batches[k]
                    if k + 1 < len(batches):
                        more = str(k + 1)
                if "gucontinue" not in q or k < len(batches):
                    pages.append(page)
            body = {"query": {"pages": pages}}
            if more:
                body["continue"] = {"gucontinue": more, "continue": "gucontinue||"}
            return self._json(body)
        self.send_response(404)
        self.end_headers()

    def log_message(self, *a):
        pass


fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
PORT[0] = fake.server_address[1]
threading.Thread(target=fake.serve_forever, daemon=True).start()
commons.API = f"http://127.0.0.1:{PORT[0]}/w/api.php"
commons.WIKI_API = f"http://127.0.0.1:{PORT[0]}/{{host}}/w/api.php"
conn = store.connect(init=True)


def status():
    return store.job_statuses(conn)["commons"]


def rows():
    return {x["name"]: x for x in conn.execute("SELECT * FROM commons_files").fetchall()}


def search_calls():
    return [a for a in asked if a[1].get("list") == "search"]


ok(commons.display_title("Kallang_Airport,_360_degree_view.webm") == "Kallang Airport, 360 degree view" and commons.display_title("A.jpg") == "A", "title from file name")
ok(commons._unix("2026-01-03T00:00:00Z") == 1767398400 and commons._unix(None) == 0, "timestamp to unix")

# 核对：直接指向媒体地址的、嵌入的算；别的文件、注释里的、别的站的不算
ok(commons._references("zh.wikipedia.org", "直链", "Direct_one.webm") and commons._references("zh.wikipedia.org", "嵌入", "Embedded one.webm")
   and not commons._references("zh.wikipedia.org", "直链", "Direct_two.webm") and not commons._references("zh.wikipedia.org", "不相关", "Lonely.webm"),
   "page check: file-page link, direct media link and embedding count; other files, comments and other sites don't")
asked.clear()

# 没填账号：error，不调接口
config["commons"]["user"] = ""
write_config()
ok(commons.run(conn) == commons.RETRY and status()["state"] == "error" and "commons.user" in status()["message"] and not asked, "no user -> error")
config["commons"]["user"] = "ExampleUser"
write_config()

# 取列表中途出错（第二页 502）：整轮作废，库里什么都没有
state["fail"] = "list"
r = commons.run(conn)
ok(r == commons.RETRY and status()["state"] == "error" and "HTTP 502" in status()["message"] and not rows() and store.kv_get(conn, "commons:last_full_list_at") is None,
   f"a page of the list failed -> error, round dropped: {status()}")
state["fail"] = None

# 正常一轮（头一个请求被限流一次，重试）
state["rate"] = 1
asked.clear()
r = commons.run(conn)
R = rows()
ok(r is None and status()["state"] == "ok" and status()["files"] == 5 and status()["used"] == 3 and set(R) == set(FILES), f"all files saved, 3 used: {status()}")
ok(asked[0][2].startswith("influencial/") and asked[0][1].get("list") == "allimages" and "aicontinue" not in asked[0][1]
   and sum(1 for a in asked if a[1].get("list") == "allimages" and "aicontinue" in a[1]) == 1, "polite UA; the rate-limited request is retried; list paged to the end")
# A：两批 globalusage 合并，只留 Wikipedia 条目页（去掉用户页、Commons 自己的页面）
ok([(x["wiki"], x["title"]) for x in R["A.jpg"]["usage"]] == [("en.wikipedia.org", "Banteay Kdei"), ("zh.wikipedia.org", "斑黛喀蒂寺"), ("de.wikipedia.org", "Banteay Kdei")]
   and R["A.jpg"]["title"] == "A" and R["A.jpg"]["media"] == "image" and R["A.jpg"]["uploaded_at"] == 1767398400 and (R["A.jpg"]["width"], R["A.jpg"]["height"]) == (640, 427),
   f"A usage merged across continued responses, Wikipedia articles only: {R['A.jpg']['usage']}")
ok(R["B.jpg"]["usage"] == [] and R["B.jpg"]["linked"] == [] and R["B.jpg"]["linked_checked_at"] is None and not any("B.jpg" in str(a[1]) and a[0].startswith("/zh") for a in asked),
   "an unused image is not searched for")
# 视频：没有 globalusage 记录的才搜；搜到的核对过才算
v1, v2, v3 = R["Aerial_view_hue.webm"], R["Lonely.webm"], R["On_ja.webm"]
ok(v1["usage"] == [] and [(x["wiki"], x["title"], x["url"]) for x in v1["linked"]] == [("zh.wikipedia.org", "顺化皇城", "https://zh.wikipedia.org/wiki/顺化皇城".replace("顺化皇城", urllib.parse.quote("顺化皇城")))]
   and v1["linked_checked_at"] is not None, f"video found by search and verified: {v1['linked']}")
ok(v2["linked"] == [] and v2["linked_checked_at"] is not None, "a search hit whose page doesn't really reference the file is dropped")
ok(v3["usage"][0]["title"] == "ビデオ" and v3["linked"] == [] and v3["linked_checked_at"] is None, "a video with globalusage is not searched")
forms = [(a[0].split("/")[1], re.fullmatch(r'insource:"(.*)"', a[1]["srsearch"]).group(1)) for a in search_calls()]
ok(("en.wikipedia.org", "Aerial view hue.webm") in forms and ("en.wikipedia.org", "Aerial_view_hue.webm") in forms and ("zh.wikipedia.org", "Lonely.webm") in forms
   and all("jpg" not in f[1] and "On_ja" not in f[1] for f in forms), f"searched each configured wiki, both spellings: {forms}")
# 缩略图：只给有页面在用的下载
ok(bytes(R["A.jpg"]["thumb"]) == b"JPEG:/thumb/A.jpg" and R["A.jpg"]["thumb_mime"] == "image/jpeg" and R["A.jpg"]["thumb_from"] == R["A.jpg"]["thumb_src"]
   and bytes(v1["thumb"]).startswith(b"JPEG:") and bytes(v3["thumb"]).startswith(b"JPEG:") and R["B.jpg"]["thumb"] is None and v2["thumb"] is None,
   "thumbnails downloaded for used files only")

# 再跑一轮：什么都没变，不重搜、不重下
n_search, n_thumb = len(search_calls()), len([a for a in asked if a[0].startswith("/thumb/")])
ok(commons.run(conn) is None and len(search_calls()) == n_search and len([a for a in asked if a[0].startswith("/thumb/")]) == n_thumb, "searched/downloaded files are left alone")
# 缩略图地址变了才重下
conn.execute("UPDATE commons_files SET thumb_from = 'http://old/' WHERE name = 'A.jpg'")
conn.commit()
commons.run(conn)
ok(len([a for a in asked if a[0].startswith("/thumb/")]) == n_thumb + 1, "thumb address changed -> downloaded again")
# 搜过满一周才重搜：这回那一页不再有了，linked 变空、这个视频就不再用
conn.execute("UPDATE commons_files SET linked_checked_at = linked_checked_at - 8 * 86400")
conn.commit()
SEARCH.pop(("zh.wikipedia.org", "Aerial_view_hue.webm"))
commons.run(conn)
R = rows()
ok(len(search_calls()) > n_search and R["Aerial_view_hue.webm"]["linked"] == [] and status()["used"] == 2, "re-searched after a week, the gone page is dropped")

# 搜不了（503）：别的照存，状态记 error、一小时后重试，没搜成的不记搜过
conn.execute("UPDATE commons_files SET linked_checked_at = NULL WHERE name = 'Lonely.webm'")
conn.commit()
state["search_fail"] = True
r = commons.run(conn)
ok(r == commons.RETRY and status()["state"] == "error" and "没搜成" in status()["message"]
   and rows()["Lonely.webm"]["linked_checked_at"] is None, f"search failed -> error, retry, not marked as searched: {status()['message']}")
state["search_fail"] = False
# 缩略图下不来：记 error，文件本身照存
conn.execute("UPDATE commons_files SET thumb = NULL WHERE name = 'On_ja.webm'")
conn.commit()
state["thumb_fail"] = True
r = commons.run(conn)
ok(r == commons.RETRY and "缩略图没下成" in status()["message"] and "On_ja.webm" in status()["message"], f"thumb failed -> error: {status()['message']}")
state["thumb_fail"] = False
ok(commons.run(conn) is None and status()["state"] == "ok" and rows()["On_ja.webm"]["thumb"] is not None, "recovers")

# 接口
(env.data / "secrets").mkdir(exist_ok=True)
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + env.extra_schema("PROD_") + env.source_readonly())
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"


def get(path, token="tok", raw=False):
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"}), timeout=10) as r:
            body = r.read()
            return r.status, (body if raw else json.loads(body)), r.headers.get("Content-Type")
    except urllib.error.HTTPError as e:
        return e.code, None, None


# 首页影像栏 Commons 那一格的条目：只给有页面在用、缩略图下载下来了的；点了去用到它的页面里排第一的 Wikipedia 条目
# （commons.prefer_wikis 里的版本在前），标题是那个条目的标题；大陆访客看不到
import items
items.CACHE_SECONDS = 0
cm = {i["name"]: i for i in items.load(conn, None, "commons.file")}
ok(set(cm) == {"Banteay Kdei", "ビデオ"}, f"homepage items: used files with a thumbnail only, titled by the linked page: {sorted(cm)}")
a = cm.get("Banteay Kdei") or {}
ok(a.get("url") == "/to/wikipedia/en/Banteay%20Kdei" and a.get("image") == {"type": "Image", "url": "/img/commons/11", "width": 640, "height": 427}
   and a.get("published") == "2026-01-03T00:00:00Z" and a.get("category") == "photo" and a.get("region") == {"deny": ["CN"]},
   f"item: links the preferred wiki (en) first, thumbnail via the proxy, not for the mainland: {a}")
s, data, ctype = get("/v1/commons/images/11", raw=True)
ok(s == 200 and data == b"JPEG:/thumb/A.jpg" and ctype == "image/jpeg", "thumbnail bytes")
ok(get("/v1/commons/images/12")[0] == 404 and get("/v1/commons/images/14")[0] == 404 and get("/v1/commons/images/abc")[0] == 404 and get("/v1/commons/images/999")[0] == 404,
   "unused files and unknown ids have no image")
ok(get("/v1/commons/images/11", token="nope")[0] == 401, "read token required")
s, body, _ = get("/v1/status")
ok(s == 200 and body["commons"] == {"files": 5, "used": 2}, f"status counts: {body and body.get('commons')}")
# 文件没了（不在最近一次全量列表里）就不给
FILES.pop("A.jpg")
conn.execute("UPDATE commons_files SET last_seen_at = last_seen_at - 10")
conn.commit()
commons.run(conn)
ok([i["name"] for i in items.load(conn, None, "commons.file")] == ["ビデオ"] and get("/v1/commons/images/11")[0] == 404, "a file gone from the list is no longer given")

srv.shutdown()
fake.shutdown()
conn.close()
env.finish()
