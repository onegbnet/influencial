"""用假的 MediaWiki 接口测 mediawiki.run 的几种情况，不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_mediawiki.py"""

import itertools, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["mediawiki"]["base"] = ""


def write_config():
    json.dump(config, open(common.CONFIG_FILE, "w"))


write_config()
import inhouse, mediawiki, store
# 几轮在同一秒里就跑完了，没了靠时间先后判断，给一个每次都往前走的时钟。
mediawiki.now = itertools.count(1_800_000_000, 10).__next__


# 假的维基：页面号 → 页面。files 是文件页上实际有的文件。
def page(i, title, ns=0, touched="2024-04-04T08:17:14Z", edited="2024-04-04T08:17:14Z", text=None, redirect=None, cats=(), links=(), images=()):
    return {"pageid": i, "ns": ns, "title": title, "touched": touched, "lastrevid": 1000 + i, "length": 100 + i, "edited": edited,
            "text": text or f"<div class=\"mw-parser-output\"><p>正文{i} {touched}</p></div>", "redirect": redirect, "cats": list(cats),
            "links": list(links), "images": list(images)}


wiki = {p["pageid"]: p for p in [
    page(1, "首页", links=[(0, "示例书甲", True), (0, "论语", False)]),
    page(2, "示例书甲", edited="2019-01-04T05:00:00Z", cats=[("译作", False), ("精选", False), ("含有受损文件链接的页面", True)], images=["Tinf.jpg"]),
    page(3, "2023年大事记"),
    page(4, "无为而治者.章", redirect="无为而治者章"),
    page(5, "无为而治者章"),
    page(60, "文件:Tinf.jpg", ns=6),
    page(61, "文件:My photo.png", ns=6),
    page(62, "文件:没有文件的说明页", ns=6),
    page(63, "文件:Logo.png", ns=6),
    page(140, "分类:译作", ns=14),
    page(800, "MediaWiki:Common.js", ns=8),
]}
wiki[2]["created"] = "2017-05-02T03:04:05Z"
files = {60: ("/images/9/9a/Tinf.jpg", 735, 1000, 668176, "image/jpeg"), 61: ("/images/0/0c/My_photo.png", 552, 640, 31950, "image/png")}
# 本地没有文件、对上了维基共享资源里同名图的文件页
commons = {63: "https://upload.wikimedia.org/wikipedia/commons/c/c9/Logo.png"}
broken_lists = set()    # 列不出来的名字空间
broken_pages = set()    # 解析不了的页面号
calls = []
BATCH = 2               # 列表一批给几个，逼出 continue


def fake_get_json(section, path, params=None):
    q = dict(params or {})
    calls.append(q)
    if path != "/api.php" or section != "mediawiki" or q.get("format") != "json" or q.get("formatversion") != 2:
        raise inhouse.FetchError(f"HTTP 404：{path}", 404)
    if q["action"] == "parse":
        p = wiki[int(q["pageid"])]
        if p["pageid"] in broken_pages:
            raise inhouse.FetchError(f"HTTP 500：{path}", 500)
        return {"parse": {"title": p["title"], "pageid": p["pageid"], "revid": p["lastrevid"], "text": p["text"], "displaytitle": p["title"],
                          "wikitext": f"源码{p['pageid']}", "images": p["images"], "sections": [{"line": "原文", "anchor": "原文", "level": "2"}],
                          "categories": [dict(category=c, sortkey="", **({"hidden": True} if hidden else {})) for c, hidden in p["cats"]],
                          "links": [dict(ns=n, title=t, exists=e) for n, t, e in p["links"]]}}, {}
    if q.get("meta") == "siteinfo":
        return {"batchcomplete": True, "query": {"general": {"sitename": "示例的世界", "mainpage": "首页", "articlepath": "/wiki/$1", "lang": "zh-cn",
                                                             "generator": "MediaWiki 1.43.11"},
                                                 "namespaces": {"0": {"id": 0, "name": ""}, "6": {"id": 6, "name": "文件"}, "14": {"id": 14, "name": "分类"}}}}, {}
    if q.get("rvdir") == "newer":
        p = wiki[int(q["pageids"])]
        return {"batchcomplete": True, "query": {"pages": [{"pageid": p["pageid"], "ns": p["ns"], "title": p["title"],
                                                            "revisions": [{"timestamp": p.get("created", "2016-03-01T00:00:00Z")}]}]}}, {}
    if "pageids" in q:
        p = wiki[int(q["pageids"])]
        return {"batchcomplete": True, "query": {"redirects": [{"from": p["title"], "to": p["redirect"]}], "pages": []}}, {}
    ns = int(q["gapnamespace"])
    if ns in broken_lists:
        return {"error": {"code": "internal_api_error", "info": "出错了"}}, {}
    items = sorted((p for p in wiki.values() if p["ns"] == ns), key=lambda p: p["pageid"])
    start = int(q.get("gapcontinue", 0))
    out = []
    for p in items[start:start + BATCH]:
        x = {"pageid": p["pageid"], "ns": p["ns"], "title": p["title"]}
        if q["prop"] == "imageinfo":
            if p["pageid"] in files:
                path_, w, h, size, mime = files[p["pageid"]]
                x.update({"imagerepository": "local", "imageinfo": [{"timestamp": "2019-01-04T05:00:00Z", "size": size, "width": w, "height": h,
                                                                    "url": "https://mw.example.org" + path_, "mime": mime, "sha1": "ab" * 20}]})
            elif p["pageid"] in commons:
                x.update({"imagerepository": "wikimediacommons", "imageinfo": [{"timestamp": "2010-01-01T00:00:00Z", "size": 1, "width": 1, "height": 1,
                                                                               "url": commons[p["pageid"]], "mime": "image/png", "sha1": "cd" * 20}]})
        else:
            x.update({"touched": p["touched"], "lastrevid": p["lastrevid"], "length": p["length"],
                      "revisions": [{"revid": p["lastrevid"], "parentid": 0, "timestamp": p["edited"]}]})
            if p["redirect"]:
                x["redirect"] = True
        out.append(x)
    d = {"query": {"pages": out}}
    if start + BATCH < len(items):
        d["continue"] = {"gapcontinue": str(start + BATCH), "continue": "gapcontinue||"}
    else:
        d["batchcomplete"] = True
    return json.loads(json.dumps(d)), {}


inhouse.get_json = fake_get_json
conn = store.connect(init=True)
def status(): return store.job_statuses(conn)["mediawiki"]
def parsed(): return [int(c["pageid"]) for c in calls if c.get("action") == "parse"]
def rows(): return {r["id"]: r for r in conn.execute("SELECT * FROM mediawiki_pages").fetchall()}
def since(): return int(store.kv_get(conn, "mediawiki:last_full_list_at", "0"))
def live(): return sorted(i for i, r in rows().items() if r["last_seen_at"] >= since())

# 1 还没接上
r = mediawiki.run(conn)
ok(r is None and status()["state"] == "ok" and "还没接上" in status()["message"] and not calls, f"not configured: {status()['message']}")

# 2 第一轮：三个名字空间的页面都解析存下（别的名字空间不取），文件列出来，站点信息进 kv
config["mediawiki"]["base"] = "http://mediawiki"
write_config()
r = mediawiki.run(conn)
st = status()
ok(r is None and st["state"] == "ok" and (st["pages"], st["categories"], st["files"]) == (4, 1, 2), f"first run: {st['message']}")
ok(live() == [1, 2, 3, 4, 5, 60, 61, 62, 63, 140] and 800 not in rows() and sorted(parsed()) == live() and "全量重取" in st["message"],
   f"pages of the wanted namespaces parsed across continues: {live()}")
x = rows()[2]
ok(x["title"] == "示例书甲" and x["ns"] == 0 and x["html"].startswith("<div class=\"mw-parser-output\">") and x["wikitext"] == "源码2"
   and x["categories"] == ["译作", "精选"] and x["images"] == ["Tinf.jpg"] and x["revid"] == 1002 and x["edited_at"] == 1546578000
   and x["created_at"] == 1493694245 and rows()[3]["created_at"] == 1456790400
   and x["touched"] == "2024-04-04T08:17:14Z" and x["redirect_to"] is None and x["sections"][0]["anchor"] == "原文" and x["raw"]["length"] == 102,
   f"page fields, hidden category left out: {x['categories']}")
ok(rows()[1]["links"] == [{"ns": 0, "title": "示例书甲", "exists": True}, {"ns": 0, "title": "论语", "exists": False}]
   and rows()[4]["redirect_to"] == "无为而治者章" and rows()[140]["ns"] == 14, "links keep whether the target exists; redirect target resolved")
f = {r["name"]: r for r in conn.execute("SELECT * FROM mediawiki_files").fetchall()}
ok(set(f) == {"Tinf.jpg", "My_photo.png"} and f["Tinf.jpg"]["path"] == "/images/9/9a/Tinf.jpg" and (f["Tinf.jpg"]["width"], f["Tinf.jpg"]["height"]) == (735, 1000)
   and f["My_photo.png"]["mime"] == "image/png" and f["Tinf.jpg"]["uploaded_at"] == 1546578000, f"files, names with underscores; page without a file and one matched from Wikimedia Commons skipped: {sorted(f)}")
info = json.loads(store.kv_get(conn, "mediawiki:siteinfo"))
ok(info["sitename"] == "示例的世界" and info["articlepath"] == "/wiki/$1" and info["namespaces"]["6"] == "文件" and info["generator"] == "MediaWiki 1.43.11",
   f"siteinfo in kv: {info['sitename']} {info['generator']}")
ok(all(c.get("disabletoc") == 1 and c.get("disableeditsection") == 1 for c in calls if c.get("action") == "parse"), "parse without toc and edit links")

# 3 没变：不解析，只把 last_seen_at 往前推
calls.clear()
before = rows()[2]["last_seen_at"]
r = mediawiki.run(conn)
ok(r is None and parsed() == [] and rows()[2]["last_seen_at"] > before and len(live()) == 10 and "本轮解析 0 页" in status()["message"],
   f"unchanged: nothing parsed: {status()['message']}")

# 3b 还没记过创建时间的（这一列是后加的）：touched 没变也重取一次，补上
conn.execute("UPDATE mediawiki_pages SET created_at = NULL WHERE id = 3")
conn.commit()
calls.clear()
mediawiki.run(conn)
ok(parsed() == [3] and rows()[3]["created_at"] == 1456790400, f"page without created_at reparsed once: {parsed()}")
calls.clear()
mediawiki.run(conn)
ok(parsed() == [], "and not again")

# 4 一页改了（touched 变了）：只重取它；链到的页面建出来了，touched 也会动
calls.clear()
wiki[3].update({"touched": "2024-05-01T00:00:00Z", "edited": "2024-05-01T00:00:00Z", "text": "<p>改过了</p>", "lastrevid": 2003})
wiki[1].update({"touched": "2024-05-01T00:00:01Z", "links": [(0, "示例书甲", True), (0, "论语", True)]})
wiki[6] = page(6, "论语")
mediawiki.run(conn)
ok(sorted(parsed()) == [1, 3, 6] and rows()[3]["html"] == "<p>改过了</p>" and rows()[3]["revid"] == 2003 and rows()[3]["edited_at"] == 1714521600
   and rows()[1]["links"][1]["exists"] is True and rows()[1]["edited_at"] == 1712218634 and 6 in live(),
   f"touched pages reparsed, new page stored: {sorted(parsed())}")

# 5 删了一页、删了一个文件
del wiki[5]
del files[61]
mediawiki.run(conn)
gone_files = [r["name"] for r in conn.execute("SELECT name FROM mediawiki_files WHERE last_seen_at < %s", (since(),)).fetchall()]
ok(5 not in live() and 5 in rows() and gone_files == ["My_photo.png"] and status()["files"] == 1 and status()["pages"] == 4,
   f"deleted page and file are gone (rows kept): {status()['message']}")

# 6 列表没取全：记 error，不把没拿到的当成删了
broken_lists.add(14)
mark = since()
r = mediawiki.run(conn)
ok(r == mediawiki.RETRY and status()["state"] == "error" and "页面列表没取全" in status()["message"] and "internal_api_error" in status()["message"]
   and since() == mark and 140 in live(), f"list failed: {status()['message']}")
broken_lists.clear()

# 7 有页面解析不了：别的照存，它留着上一次的内容，过一会儿再试；好了以后补上
wiki[2].update({"touched": "2024-06-01T00:00:00Z", "text": "<p>新版</p>"})
wiki[7] = page(7, "新页面")
broken_pages.update({2, 7})
r = mediawiki.run(conn)
ok(r == mediawiki.RETRY and status()["state"] == "error" and "2 页没解析成" in status()["message"] and since() > mark,
   f"some pages failed to parse: {status()['message']}")
ok(2 in live() and rows()[2]["touched"] == "2024-04-04T08:17:14Z" and "新版" not in rows()[2]["html"] and 7 not in rows(),
   "failed page keeps its old content and stays listed; a new page that failed is not stored yet")
broken_pages.clear()
calls.clear()
r = mediawiki.run(conn)
ok(r is None and sorted(parsed()) == [2, 7] and rows()[2]["html"] == "<p>新版</p>" and 7 in live() and status()["state"] == "ok", "retried and caught up")

# 8 全量重取：touched 没动也都重取（皮肤、扩展、设置变了正文会变）
config["mediawiki"]["refresh_seconds"] = 0
write_config()
calls.clear()
mediawiki.run(conn)
ok(sorted(parsed()) == live() and "全量重取" in status()["message"], "full refresh reparses everything")

# 状态接口里的条数（接口进程只读数据源库）
import api, urllib.request
SECRETS = env.data / "secrets" / "influencial.env"
SECRETS.parent.mkdir(exist_ok=True)
SECRETS.write_text("INFLUENCIAL_API_TOKEN=tok\n" + env.extra_schema("PROD_") + env.source_readonly())
srv = api.start(port=0)
with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/v1/status", headers={"Authorization": "Bearer tok"}), timeout=10) as resp:
    st = json.loads(resp.read())
ok(st["mediawiki"] == {"pages": 5, "categories": 1, "files": 1, "on_site": False} and st["jobs"]["mediawiki"]["state"] == "ok", f"status has mediawiki counts: {st['mediawiki']}")
srv.shutdown()

conn.close()
env.finish()
