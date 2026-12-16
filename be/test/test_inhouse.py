"""测所有者两个编辑后台（WordPress、MediaWiki）的读接口：正文整理（inhouse_html.py）、首页的池子、单篇、图、
后台勾选文章、维基的开关（inhouse_api.py）。
图用本机起的假后台，不联网（数据库用 PG 测试库）。用法：python3 be/test/test_inhouse.py"""

import json, os, sys, threading, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["wordpress"]["feed_sites"] = ["diary"]
config["wordpress"]["all_shown_sites"] = []
config["mediawiki"]["on_site"] = True
config["mediawiki"]["feed_exclude_categories"] = ["私人资料", "Imported vocabulary"]
config["mediawiki"]["feed_ignore_categories"] = ["含有受损文件链接的页面", "方案", "草稿"]


def write_config():
    json.dump(config, open(common.CONFIG_FILE, "w"))


write_config()
import inhouse_html as h
from inhouse_html import Lookup, clean, excerpt

# ---- 正文整理 ----
lk = Lookup(sites={"diary", "journal", "games"},
            posts={("diary", 11363), ("diary", 9932), ("journal", 6), ("diary", 11650), ("diary", 77), ("journal", 77)},
            post_sites={11363: {"diary"}, 9932: {"diary"}, 6: {"journal"}, 11650: {"diary"}, 77: {"diary", "journal"}},
            uploads={"sites/3/2022/11/a.jpg", "sites/3/2017/04/b-216x300.png", "sites/3/2017/04/b.png"},
            wiki={"示例书甲": "示例书甲", "Effective Modern C++": "Effective Modern C++", "首页": "首页"},
            wiki_files={"9/9a/Tinf.jpg", "e/e1/中文.png"}, flickr={"5207450421", "123456789"})
lk.namespaces |= {"文件", "分类"}


def c(s):
    return clean(s, lk)


# 文章
ok(c('<a href="https://site.example/diary/it/11363">x</a>') == '<a href="/diary/11363">x</a>', "old site post by path")
ok(c('<a href="https://diary.site.example/it/9932">x</a>') == '<a href="/diary/9932">x</a>', "old subdomain post")
ok(c('<a href="http://site.example/blog/diary/it/9932" target="_blank">x</a>') == '<a href="/diary/9932">x</a>', "/blog/{site}/… and target dropped on internal links")
ok(c('<a href="https://wp.example.org/diary/memorials/11650">x</a>') == '<a href="/diary/11650">x</a>', "editor's own permalink")
ok(c('<a href="http://blog.older.example/?p=6">x</a>') == '<a href="/journal/6">x</a>', "?p= with no site: unique id across sites")
ok(c('<a href="http://blog.older.example/?p=77">两边都有</a>') == "两边都有", "ambiguous id unwrapped")
lk.post_sites[8] = {"journal"}
ok(c('<a href="http://blog.older.example/?p=8">没勾选</a>') == "没勾选" and c('<a href="https://site.example/journal/8">没勾选</a>') == "没勾选",
   "post that exists but is not picked: unwrapped, with or without the site in the address")
ok(c('<a href="https://site.example/journal/it/11363">x</a>') == "x", "explicit site that does not have the id: unwrapped, not guessed")
ok(c('<p><a href="http://site.example/jottings/44">旧随笔</a>还在</p>') == "<p>旧随笔还在</p>", "deleted site's post: link removed, text kept")
ok(c('<a href="http://site.example/r/160002">短链</a>') == "短链", "unknown own-site path unwrapped")
# 上传的图
ok(c('<img src="https://old.cdn-old.example/diary/wp-content/uploads/sites/3/2022/11/a.jpg?imageView2/1/w/640" width="640" alt="图">')
   == '<img src="/img/wp/sites/3/2022/11/a.jpg" width="640" alt="图" loading="lazy" decoding="async">', "upload on the old CDN, query dropped")
ok(c('<a href="https://site.example/diary/wp-content/uploads/sites/3/2017/04/b.png"><img src="https://site.example/diary/wp-content/uploads/sites/3/2017/04/b-216x300.png" srcset="https://site.example/diary/wp-content/uploads/sites/3/2017/04/b-216x300.png 216w, https://site.example/diary/wp-content/uploads/sites/3/2017/04/gone.png 600w"></a>')
   == '<a href="/img/wp/sites/3/2017/04/b.png"><img src="/img/wp/sites/3/2017/04/b-216x300.png" srcset="/img/wp/sites/3/2017/04/b-216x300.png 216w" loading="lazy" decoding="async"></a>',
   "link to the full image; srcset keeps only known files")
ok(c('<p>前<img src="http://site.example/wp-content/uploads/2010/07/in-w12.png">后</p>') == "<p>前后</p>", "missing upload: image removed")
ok(c('<img src="https://example.com/a.png">') == "", "external image removed (CSP only allows our own)")
# Flickr
ok(c('<a href="/photo/5207450421"><img src="/photo/image/5207450421/large"></a>')
   == '<a href="/photo/5207450421"><img src="/image/5207450421" loading="lazy" decoding="async"></a>', "old site's photo page and image")
ok(c('<img src="https://farm6.cdn-old.example/5203/123456789_abcdef0123_z.jpg">') == '<img src="/image/123456789/z" loading="lazy" decoding="async">'
   and c('<img src="https://farm6.cdn-old.example/5203/123456789_abcdef0123_b.jpg">').startswith('<img src="/image/123456789/l"')
   and c('<img src="https://farm6.cdn-old.example/5203/123456789_abcdef0123.jpg">').startswith('<img src="/image/123456789/m"'),
   "Flickr mirror: file suffix to page size (z→z, b→l, none→m)")
ok(c('<a href="https://photostream.site.example/id/5207450421/">x</a>') == '<a href="/photo/5207450421">x</a>'
   and c('<a href="/photo/999">x</a><img src="/photo/image/999/large">') == "x", "photostream link; unknown photo dropped")
# 站外、协议
ok(c('<a href="http://www.microsoft.com/x" target="_blank">微软</a>') == '<a href="http://www.microsoft.com/x" target="_blank" rel="nofollow noopener">微软</a>', "external link kept")
ok(c('<a href="https://example.org/photo/1">本站</a>') == '<a href="https://example.org/photo/1" rel="nofollow noopener">本站</a>', "the live site is not an old host")
ok(c('<a href="javascript:alert(1)">x</a><a href="telnet://bbs.sjtu.edu.cn">bbs</a>') == "xbbs", "javascript: and other schemes unwrapped")
ok(c('<a href="mailto:a@b.c">信</a>') == '<a href="mailto:a@b.c" rel="nofollow noopener">信</a>', "mailto kept")
ok(c('<a href="%E8%AF%84">相对</a>') == "相对", "relative path without slash unwrapped")
ok(c('<a href="#cite_note-1">[1]</a><a name="top"></a>') == '<a href="#cite_note-1">[1]</a><a name="top"></a>', "fragments and named anchors kept")
# 维基
ok(c('<p><a href="/index.php?title=%E8%AE%BA%E8%AF%AD&amp;action=edit&amp;redlink=1" class="new" title="论语（页面不存在）">论语</a> &gt; 述而篇</p>')
   == "<p>论语 &gt; 述而篇</p>", "redlink unwrapped, entity kept")
ok(c('<a href="/wiki/%E7%A4%BA%E4%BE%8B%E4%B9%A6%E7%94%B2#x" title="示例书甲">示例书甲</a>') == '<a href="/wiki/%E7%A4%BA%E4%BE%8B%E4%B9%A6%E7%94%B2#x" title="示例书甲">示例书甲</a>',
   "existing entry with fragment")
ok(c('<a href="/wiki/Effective_modern_C%2B%2B">x</a>') == "x" and c('<a href="/wiki/effective_Modern_C%2B%2B">x</a>') == '<a href="/wiki/Effective_Modern_C++">x</a>',
   "title normalised like MediaWiki: underscores, first letter upper (only the first); + not escaped")
ok(h.wiki_path("C++示例") == "/wiki/C++%E7%A4%BA%E4%BE%8B" and h.wiki_path("a?b#c&d=e") == "/wiki/a%3Fb%23c&d=e",
   "wiki path keeps the characters that are legal in a path (Astro 404s on %2B next to other escapes)")
ok(c('<a href="https://site.example/wiki/%E9%A6%96%E9%A1%B5">维基</a>') == '<a href="/wiki/%E9%A6%96%E9%A1%B5">维基</a>', "old site's wiki link")
ok(c('<a href="/wiki/%E5%88%86%E7%B1%BB:%E7%BF%BB%E8%AF%91%E4%BD%9C%E5%93%81">分类</a><a href="/wiki/Special:Search">搜</a>') == "分类搜", "other namespaces unwrapped")
ok(c('<figure typeof="mw:File/Thumb"><a href="/wiki/%E6%96%87%E4%BB%B6:Tinf.jpg" class="mw-file-description"><img src="/images/thumb/9/9a/Tinf.jpg/300px-Tinf.jpg" decoding="async" width="300" height="408" class="mw-file-element" srcset="/images/thumb/9/9a/Tinf.jpg/450px-Tinf.jpg 1.5x, /images/9/9a/Tinf.jpg 2x" /></a><figcaption>图书封面</figcaption></figure>')
   == '<figure><img src="/img/mw/thumb/9/9a/Tinf.jpg/300px-Tinf.jpg" srcset="/img/mw/thumb/9/9a/Tinf.jpg/450px-Tinf.jpg 1.5x, /img/mw/9/9a/Tinf.jpg 2x" width="300" height="408" class="mw-file-element" loading="lazy" decoding="async"><figcaption>图书封面</figcaption></figure>',
   "file page link removed around the image; thumbs proxied")
ok(c('<img src="/images/e/e1/%E4%B8%AD%E6%96%87.png">') == '<img src="/img/mw/e/e1/%E4%B8%AD%E6%96%87.png" loading="lazy" decoding="async">'
   and c('<img src="/images/thumb/0/00/Nope.jpg/300px-Nope.jpg">') == "", "non-ASCII file name; unknown file dropped")
ok(c('<figure typeof="mw:Error mw:File/Thumb"><a href="/index.php?title=Special:Upload&amp;wpDestFile=Itow.jpg" class="new"><span>文件:Itow.jpg</span></a><figcaption>图书封面</figcaption></figure><p>ISBN</p>')
   == "<p>ISBN</p>", "broken file: whole figure removed")
# 去掉的东西
ok(c('<p onclick="x()" style="color: #ff0000; padding-left: 30px">a<script>alert("<p>")</script><iframe src="x"><p>in</p></iframe>b</p>')
   == '<p style="padding-left: 30px">ab</p>', "scripts, frames, handlers, colors removed; indentation kept")
ok(c('<font color="#ff0000">红</font><span style="color: #f00">色</span><!-- 注释 --><form method="get"><div>表</div></form>')
   == "红<span>色</span><div>表</div>", "font and form unwrapped, comment dropped, color-only style dropped")
ok(c('<p style="background:url(x)">x</p><td data-x="1" colspan="2">y</td>') == '<p>x</p><td colspan="2">y</td>', "only known attributes")
ok(c('<p title="&quot;引&quot; &amp; 号">&#8220;x&#8221; &amp; &lt;y&gt;</p>') == '<p title="&quot;引&quot; &amp; 号">&#8220;x&#8221; &amp; &lt;y&gt;</p>', "entities and attributes escaped")
ok(c('<p><a href="http://example.com">没关上</p>') == '<p><a href="http://example.com" rel="nofollow noopener">没关上</p></a>', "unclosed anchor closed at the end")
ok(c('<h1>一</h1><h2>二</h2><h6>六</h6>') == "<h2>一</h2><h3>二</h3><h6>六</h6>" and c("<h2>二</h2><h3>三</h3>") == "<h2>二</h2><h3>三</h3>",
   "headings shifted so the top one is h2 (the page title is the h1)")

# 摘要
ok(excerpt('<p>论语 &gt; 述而篇</p><h2>原文</h2><p>子曰：“三人行。”</p><h2>英译</h2><p>Confucius said.</p>') == "子曰：“三人行。” Confucius said.",
   "excerpt: breadcrumb and headings skipped")
ok(excerpt('<figure><img src="x"><figcaption>图书封面</figcaption></figure><p>原作名：A<sup class="reference">[1]</sup></p><ul><li>一</li></ul>') == "原作名：A 一",
   "captions and footnote marks skipped; list items count")
ok(len(excerpt("<p>" + "字" * 500 + "</p>")) == 200 and excerpt("<p>a<br>b</p>") == "a b" and excerpt("没有段落的文字") == "没有段落的文字", "excerpt limit, br, no paragraphs")
ok(h.text('<span class="mw-page-title-main">郑晓东</span>') == "郑晓东" and h.text("&#8220;引&#8221; &amp; 号") == "“引” & 号", "plain text titles")

# ---- 接口 ----
import api, inhouse, inhouse_api, store

conn = store.connect(init=True)
NOW = 1_800_000_000
store.kv_set(conn, "wordpress:last_full_list_at", NOW)
store.kv_set(conn, "mediawiki:last_full_list_at", NOW)
store.kv_set(conn, "flickr:last_full_list_at", NOW)
store.kv_set(conn, "mediawiki:siteinfo", json.dumps({"namespaces": {"0": "", "6": "文件", "14": "分类"}}))
for site, name, seen in [("diary", "示例博客", NOW), ("journal", "建站手记", NOW), ("notes", "随笔", NOW - 10)]:
    conn.execute("INSERT INTO wordpress_sites VALUES (%s, %s, %s, '', '{}', 0, %s)", (site, name, "副标题 &amp; 说明", seen))
for site, tax, tid, name in [("diary", "category", 5, "生活见闻"), ("diary", "category", 6, "纪念日"), ("diary", "post_tag", 9, "标签 &amp; 一"),
                             ("journal", "category", 5, "运营变更")]:
    conn.execute("INSERT INTO wordpress_terms VALUES (%s, %s, %s, %s, '', 0, 1, '{}', 0, %s)", (site, tax, tid, name, NOW))


def wp(site, pid, title, content, published, kind="post", seen=NOW, cats=(5,), tags=(), featured=0):
    conn.execute("INSERT INTO wordpress_posts VALUES (%s, %s, %s, '', '', %s, '', %s, %s, %s, '', %s, %s, %s, false, 'standard', '{}', 0, %s)",
                 (site, pid, kind, title, content, published, published + 5, json.dumps(list(cats)), json.dumps(list(tags)), featured, seen))


wp("diary", 11650, "AY2023 &#8211; 回顾", '<p>正文开头。</p><p>看<a href="https://site.example/journal/ideas/187">旧文</a>和<a href="https://site.example/diary/life/9993">撤了的</a>。</p>'
   '<img src="https://old.cdn-old.example/diary/wp-content/uploads/sites/3/2022/11/a.jpg"><img src="/photo/image/5207450421/large">', 1706000000, cats=(5, 6), tags=(9,), featured=4)
wp("diary", 11591, "第二篇", '<p>二<img src="https://site.example/diary/wp-content/uploads/sites/3/2022/11/b%20c.jpg?x=1&amp;y=2">'
   '<a href="https://site.example/wiki/%E7%A4%BA%E4%BE%8B%E4%B9%A6%E7%94%B2">维基</a></p>', 1700000000, featured=1)
wp("diary", 9993, "撤回了", "<p>x</p>", 1600000000, seen=NOW - 10)
wp("diary", 2, "关于", "<p>页面</p>", 1500000000, kind="page")
wp("journal", 187, "建站一篇", "<p>手记</p>", 1300000000)
wp("notes", 44, "随笔", "<p>站点没了</p>", 1200000000)
conn.execute("INSERT INTO wordpress_media VALUES ('diary', 1, 11650, 'image/jpeg', '/wp-content/uploads/sites/3/2022/11/a.jpg', 640, 480, '', '', %s, '{}', 0, %s)",
             (json.dumps({"medium": {"path": "/wp-content/uploads/sites/3/2022/11/a-300x225.jpg", "width": 300, "height": 225}}), NOW))
conn.execute("INSERT INTO wordpress_media VALUES ('diary', 2, 0, 'image/png', '/wp-content/uploads/sites/3/2022/11/old.png', 1, 1, '', '', '{}', '{}', 0, %s)", (NOW - 10,))
conn.execute("INSERT INTO wordpress_media VALUES ('diary', 3, 11591, 'image/jpeg', '/wp-content/uploads/sites/3/2022/11/b%%20c.jpg', 1, 1, '', '', '{}', '{}', 0, %s)", (NOW,))
conn.execute("INSERT INTO wordpress_media VALUES ('diary', 4, 11650, 'image/jpeg', '/wp-content/uploads/sites/3/2022/11/cover.jpg', 1600, 900, '', '', %s, '{}', 0, %s)",
             (json.dumps({"large": {"path": "/wp-content/uploads/sites/3/2022/11/cover-1024x576.jpg", "width": 1024, "height": 576}}), NOW))
conn.execute("INSERT INTO flickr_photos (id, title, description, media, date_taken, uploaded_at, updated_at, tags, sizes, raw, first_seen_at, last_seen_at)"
             " VALUES ('5207450421', '', '', 'photo', '', 0, 0, '[]', '{}', '{}', 0, %s)", (NOW,))


def mw(pid, title, html, cats=(), ns=0, created=1500000000, redirect=None, seen=NOW, display=None):
    conn.execute("INSERT INTO mediawiki_pages (id, ns, title, touched, revid, edited_at, created_at, length, redirect_to, display_title, html, wikitext,"
                 " categories, links, images, sections, raw, first_seen_at, last_seen_at)"
                 " VALUES (%s, %s, %s, '', 1, %s, %s, 1, %s, %s, %s, '', %s, '[]', '[]', '[]', '{}', 0, %s)",
                 (pid, ns, title, (created or 0) + 100, created, redirect, display or f'<span class="mw-page-title-main">{title}</span>', html,
                  json.dumps(list(cats)), seen))


mw(1, "首页", "<p>欢迎</p>")
mw(2, "三人行必有我师焉章", '<p><a href="/index.php?title=%E8%AE%BA%E8%AF%AD&amp;action=edit&amp;redlink=1" class="new">论语</a> &gt; 述而篇</p><h2>原文</h2><p>子曰：三人行。</p>',
   cats=["论语章句译注"], created=1450000000)
mw(3, "示例书甲", '<figure><a href="/wiki/%E6%96%87%E4%BB%B6:Tinf.jpg" class="mw-file-description"><img src="/images/thumb/9/9a/Tinf.jpg/300px-Tinf.jpg"></a></figure>'
   '<p>见<a href="/wiki/%E4%B8%89%E4%BA%BA%E8%A1%8C%E5%BF%85%E6%9C%89%E6%88%91%E5%B8%88%E7%84%89%E7%AB%A0">三人行</a></p>', cats=["译作", "精选"])
mw(4, "2023年大事记", "<h1>一月</h1><p>事</p>", cats=["大事年表"])
mw(5, "Foaf:name", "<p>词表</p>", cats=["Imported_vocabulary"])
mw(6, "郑晓东", "<p>外公</p>")
mw(7, "IT人在路上", "<p>书</p>", cats=["含有受损文件链接的页面", "方案"], created=None)
mw(8, "删了的", "<p>x</p>", cats=["译作"], seen=NOW - 10)
mw(10, "孟懿子问孝章", "<p>子曰：无违。</p>", cats=["论语章句译注"], created=1440000000)
mw(11, "示例书乙", "<p>书</p>", cats=["译作"], created=1300000000)
mw(12, "淇奥", "<p>诗</p>", cats=["草稿"], created=1200000000)
mw(13, "2024年大事记", "<p>事</p>", cats=["大事年表", "草稿"], created=1100000000)
mw(9, "无为而治者.章", "", redirect="三人行必有我师焉章")
mw(140, "分类:大事年表", "", ns=14, cats=["私人资料"])
mw(141, "分类:私人资料", "", ns=14)
conn.execute("INSERT INTO mediawiki_files VALUES ('Tinf.jpg', '/images/9/9a/Tinf.jpg', 735, 1000, 1, 'image/jpeg', '', 0, '{}', 0, %s)", (NOW,))
conn.commit()

# 假的 wp、mediawiki：只认图片地址，记下被问了什么。
asked = []


class Backend(BaseHTTPRequestHandler):
    def do_GET(self):
        asked.append((self.path, self.headers.get("Host"), self.headers.get("Accept")))
        if self.path.endswith(".html"):
            body, ctype = b"<html></html>", "text/html"
        else:
            body, ctype = b"\x89PNG fake", "image/png"
        self.send_response(404 if "missing" in self.path else 200)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


backend = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
threading.Thread(target=backend.serve_forever, daemon=True).start()
config["wordpress"]["base"] = config["mediawiki"]["base"] = f"http://127.0.0.1:{backend.server_address[1]}"
write_config()

(env.data / "secrets").mkdir(exist_ok=True)
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + env.extra_schema("PROD_") + env.source_readonly())
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"


def put(body, token="adm"):
    r = urllib.request.Request(base + "/v1/admin/wordpress", data=json.dumps(body).encode(), method="PUT",
                               headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def get(path, raw=False, token="tok"):
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"}), timeout=10) as r:
            body = r.read()
            json_body = r.headers.get("Content-Type", "").startswith("application/json")
            return r.status, (json.loads(body) if json_body and not raw else body), r.headers
    except urllib.error.HTTPError as e:
        return e.code, None, e.headers


s, body, _ = get("/v1/wordpress/sites")
ok(s == 200 and [x["site"] for x in body["items"]] == ["diary", "journal"] and body["items"][0]["description"] == "副标题 & 说明", f"live sites: {body}")

# 后台勾选：还没勾过就一篇都不给
ok(get("/v1/wordpress/posts")[1] == {"items": []} and get("/v1/wordpress/posts?feed=1")[1] == {"items": []}
   and get("/v1/wordpress/posts/diary/11650")[0] == 404 and get("/v1/wordpress/uploads/sites/3/2022/11/a.jpg")[0] == 404,
   "nothing picked yet: no posts, no pages, no images")
s, body, _ = get("/v1/admin/wordpress", token="adm")
ok(s == 200 and body["sites"] == [{"site": "diary", "name": "示例博客", "feed": True, "all_shown": False}, {"site": "journal", "name": "建站手记", "feed": False, "all_shown": False}]
   and [(x["site"], x["id"], x["shown"]) for x in body["items"]] == [("diary", 11650, False), ("diary", 11591, False), ("journal", 187, False)]
   and body["items"][0]["categories"] == ["生活见闻", "纪念日"] and body["items"][0]["title"] == "AY2023 – 回顾",
   f"admin list: every live published post, newest first: {body}")
ok(get("/v1/admin/wordpress")[0] == 401 and put({"site": "diary", "ids": []}, token="tok")[0] == 401, "read token can't touch the picks")
ok(put({"site": "notes", "ids": [44]}) == (400, {"error": "unknown_site", "message": "没有这个站点：notes"})
   and put({"site": "diary", "ids": [11650, 9993]})[1]["error"] == "unknown_post" and put({"site": "diary", "ids": [2]})[1]["error"] == "unknown_post"
   and put({"site": "journal", "ids": [11650]})[1]["error"] == "unknown_post"
   and put({"site": "diary", "ids": ["11650"]})[1]["error"] == "bad_ids" and put({"ids": [11650]})[1]["error"] == "bad_ids",
   "only live published posts of that site; ids are numbers")
ok(put({"site": "diary", "ids": [11650, 11650]}) == (200, {"site": "diary", "ids": [11650]}), "pick one, duplicates dropped")
s, body, _ = get("/v1/wordpress/posts/diary/11650")
ok(s == 200 and '看旧文和撤了的' in body["html"], f"link to a post that isn't picked is unwrapped: {body and body['html']}")
ok(get("/v1/wordpress/posts/diary/11591")[0] == 404 and [x["id"] for x in get("/v1/wordpress/posts")[1]["items"]] == [11650],
   "unpicked post: no page, not listed")
ok(get("/v1/wordpress/uploads/sites/3/2022/11/a.jpg")[0] == 200 and get("/v1/wordpress/uploads/sites/3/2022/11/b%20c.jpg")[0] == 404
   and get("/v1/wordpress/uploads/sites/3/2022/11/a-300x225.jpg")[0] == 404,
   "images only when a picked post uses them (a thumb size the post doesn't use isn't given either)")
ok(body["cover"] == {"path": "sites/3/2022/11/cover-1024x576.jpg", "width": 1024, "height": 576}
   and get("/v1/wordpress/uploads/sites/3/2022/11/cover-1024x576.jpg")[0] == 200 and get("/v1/wordpress/uploads/sites/3/2022/11/cover.jpg")[0] == 404,
   f"featured image: the large size is the cover and is served though the post body doesn't use it: {body['cover']}")
ok(put({"site": "diary", "ids": [11650, 11591]})[0] == 200 and put({"site": "journal", "ids": [187]})[0] == 200
   and get("/v1/wordpress/uploads/sites/3/2022/11/b%20c.jpg")[0] == 200, "pick per site; encoded name, query and &amp; in the reference")
ok(get("/v1/wordpress/posts/diary/11591")[1]["cover"] == {"path": "sites/3/2022/11/a.jpg", "width": 640, "height": 480}
   and get("/v1/wordpress/posts/journal/187")[1]["cover"] is None, "no large size -> the original; none set -> None")
ok([(x["site"], x["id"], x["shown"]) for x in get("/v1/admin/wordpress", token="adm")[1]["items"]] == [("diary", 11650, True), ("diary", 11591, True), ("journal", 187, True)],
   "admin list shows the picks")
s, body, _ = get("/v1/wordpress/posts?feed=1")
ok(s == 200 and [(x["site"], x["id"]) for x in body["items"]] == [("diary", 11650), ("diary", 11591)], f"feed: only feed sites, picked posts, newest first: {body}")
it = body["items"][0]
ok(it == {"site": "diary", "site_name": "示例博客", "id": 11650, "title": "AY2023 – 回顾", "excerpt": "正文开头。 看旧文和撤了的。",
          "published_at": "2024-01-23T08:53:20Z", "modified_at": "2024-01-23T08:53:25Z", "categories": ["生活见闻", "纪念日"]}, f"list item: {it}")
ok([x["id"] for x in get("/v1/wordpress/posts?site=journal")[1]["items"]] == [187]
   and len(get("/v1/wordpress/posts")[1]["items"]) == 3 and get("/v1/wordpress/posts?site=notes")[1]["items"] == [],
   "site filter; deleted site's posts not listed")
s, body, _ = get("/v1/wordpress/posts/diary/11650")
ok(s == 200 and body["html"] == '<p>正文开头。</p><p>看<a href="/journal/187">旧文</a>和撤了的。</p><img src="/img/wp/sites/3/2022/11/a.jpg" loading="lazy" decoding="async"><img src="/image/5207450421" loading="lazy" decoding="async">'
   and body["tags"] == ["标签 & 一"] and body["categories"] == ["生活见闻", "纪念日"] and body["site_name"] == "示例博客", f"one post, body cleaned: {body}")
ok(all(get(p)[0] == 404 for p in ["/v1/wordpress/posts/diary/9993", "/v1/wordpress/posts/journal/11650", "/v1/wordpress/posts/diary/2",
                                  "/v1/wordpress/posts/diary/x", "/v1/wordpress/posts/notes/44"]),
   "404: retracted, wrong site, a page, bad id, deleted site")

s, body, _ = get("/v1/mediawiki/pages?feed=1")
ok(s == 200 and [(x["title"], x["categories"]) for x in body["items"]] == [("示例书甲", ["译作", "精选"]), ("三人行必有我师焉章", ["论语章句译注"]),
                                                                          ("孟懿子问孝章", ["论语章句译注"]), ("示例书乙", ["译作"])],
   "feed: entries in personal categories (via subcategory) out even if also elsewhere; ignored categories don't count "
   f"(IT人在路上 and 淇奥 have none left); uncategorised out; newest first: {[(x['title'], x['categories']) for x in body['items']]}")
it = body["items"][1]
ok(it["excerpt"] == "子曰：三人行。" and it["display_title"] == "三人行必有我师焉章" and it["created_at"] == "2015-12-13T09:46:40Z",
   f"entry fields: {it}")
config["mediawiki"]["feed_ignore_categories"] = ["含有受损文件链接的页面"]
write_config()
body = get("/v1/mediawiki/pages?feed=1")[1]
ok([x["title"] for x in body["items"]] == ["示例书甲", "三人行必有我师焉章", "孟懿子问孝章", "示例书乙", "淇奥", "IT人在路上"]
   and body["items"][-1]["categories"] == ["方案"] and body["items"][-1]["created_at"] is None,
   "config read on every request; an ignored category is dropped but its entry stays via another one")
config["mediawiki"]["feed_ignore_categories"] = ["含有受损文件链接的页面", "方案", "草稿"]
write_config()
ok(sorted(x["title"] for x in get("/v1/mediawiki/pages")[1]["items"]) == sorted(["首页", "三人行必有我师焉章", "示例书甲", "2023年大事记", "Foaf:name", "郑晓东", "IT人在路上",
                                                                              "孟懿子问孝章", "示例书乙", "淇奥", "2024年大事记"]),
   "without feed: every live entry, no redirects")
s, body, _ = get("/v1/mediawiki/pages/%E7%A4%BA%E4%BE%8B%E4%B9%A6%E7%94%B2")
ok(s == 200 and body["html"] == '<figure><img src="/img/mw/thumb/9/9a/Tinf.jpg/300px-Tinf.jpg" loading="lazy" decoding="async"></figure>'
   '<p>见<a href="/wiki/%E4%B8%89%E4%BA%BA%E8%A1%8C%E5%BF%85%E6%9C%89%E6%88%91%E5%B8%88%E7%84%89%E7%AB%A0">三人行</a></p>' and body["categories"] == ["译作", "精选"],
   f"one entry, body cleaned: {body}")
ok(get("/v1/mediawiki/pages/2023%E5%B9%B4%E5%A4%A7%E4%BA%8B%E8%AE%B0")[1]["html"] == "<h2>一月</h2><p>事</p>", "personal entries still have a page")
ok(get("/v1/mediawiki/pages/%E6%97%A0%E4%B8%BA%E8%80%8C%E6%B2%BB%E8%80%85.%E7%AB%A0")[1] == {"title": "无为而治者.章", "redirect_to": "三人行必有我师焉章"}, "redirect")
ok(get("/v1/mediawiki/pages/Foaf_name")[0] == 404 and get("/v1/mediawiki/pages/Foaf:name")[0] == 200 and get("/v1/mediawiki/pages/foaf:name")[0] == 200
   and get("/v1/mediawiki/pages/%E5%88%A0%E4%BA%86%E7%9A%84")[0] == 404 and get("/v1/mediawiki/pages/%E5%88%86%E7%B1%BB:%E5%A4%A7%E4%BA%8B%E5%B9%B4%E8%A1%A8")[0] == 404,
   "title normalised; deleted entry and category pages 404")

# 图：表里有的才去后台取，带对外的主机名，只给图片
s, data, hd = get("/v1/wordpress/uploads/sites/3/2022/11/a.jpg", raw=True)
ok(s == 200 and data == b"\x89PNG fake" and hd["Content-Type"] == "image/png"
   and asked[-1] == ("/wp-content/uploads/sites/3/2022/11/a.jpg", "wp.example.org", "image/*"), f"wp upload fetched: {asked[-1:]}")
n = len(asked)
ok(get("/v1/wordpress/uploads/sites/3/2022/11/old.png")[0] == 404 and get("/v1/wordpress/uploads/sites/3/2022/11/x.jpg")[0] == 404 and len(asked) == n,
   "unknown or gone upload: 404 without asking the backend")
s, data, _ = get("/v1/mediawiki/images/thumb/9/9a/Tinf.jpg/450px-Tinf.jpg", raw=True)
ok(s == 200 and asked[-1][:2] == ("/images/thumb/9/9a/Tinf.jpg/450px-Tinf.jpg", "mw.example.org") and get("/v1/mediawiki/images/9/9a/Tinf.jpg")[0] == 200,
   "wiki thumb and original")
ok(get("/v1/mediawiki/images/0/00/Nope.jpg")[0] == 404 and get("/v1/mediawiki/images/thumb/0/00/Nope.jpg/1px-Nope.jpg")[0] == 404, "unknown wiki file 404")
conn.execute("INSERT INTO mediawiki_files VALUES ('missing.png', '/images/1/11/missing.png', 1, 1, 1, 'image/png', '', 0, '{}', 0, %s)", (NOW,))
conn.execute("INSERT INTO mediawiki_files VALUES ('page.html', '/images/2/22/page.html', 1, 1, 1, 'text/html', '', 0, '{}', 0, %s)", (NOW,))
conn.commit()
ok(get("/v1/mediawiki/images/1/11/missing.png")[0] == 404 and get("/v1/mediawiki/images/2/22/page.html")[0] == 404, "backend 404 and non-image: 404")
config["mediawiki"]["base"] = "http://127.0.0.1:1"
write_config()
ok(get("/v1/mediawiki/images/9/9a/Tinf.jpg")[0] == 502, "backend down: 502")

# 维基的开关：关着时条目、图都没有，文章里链到维基的去掉链接；内容还在库里
ok('<a href="/wiki/%E7%A4%BA%E4%BE%8B%E4%B9%A6%E7%94%B2">维基</a>' in get("/v1/wordpress/posts/diary/11591")[1]["html"], "wiki on: link to the entry")
config["mediawiki"]["on_site"] = False
write_config()
n = len(asked)
ok(get("/v1/mediawiki/pages")[1] == {"items": []} and get("/v1/mediawiki/pages?feed=1")[1] == {"items": []}
   and get("/v1/mediawiki/pages/%E7%A4%BA%E4%BE%8B%E4%B9%A6%E7%94%B2")[0] == 404
   and get("/v1/mediawiki/pages/%E6%97%A0%E4%B8%BA%E8%80%8C%E6%B2%BB%E8%80%85.%E7%AB%A0")[0] == 404
   and get("/v1/mediawiki/images/9/9a/Tinf.jpg")[0] == 404 and len(asked) == n,
   "wiki off: no entries, no redirects, no images (backend not asked)")
ok(get("/v1/wordpress/posts/diary/11591")[1]["html"] == '<p>二<img src="/img/wp/sites/3/2022/11/b%20c.jpg" loading="lazy" decoding="async">维基</p>',
   "wiki off: link to the entry unwrapped in posts")
ok(conn.execute("SELECT COUNT(*) AS n FROM mediawiki_pages").fetchone()["n"] > 0, "wiki content stays in the source database")
s, body, _ = get("/v1/status")
ok(s == 200 and body["mediawiki"]["on_site"] is False and body["wordpress"]["shown"] == 3 and body["wordpress"]["posts"] == 4,
   f"status: picked posts and the wiki switch: {body and (body['wordpress'], body['mediawiki'])}")
ok(put({"site": "journal", "ids": []}) == (200, {"site": "journal", "ids": []}) and get("/v1/wordpress/posts?site=journal")[1] == {"items": []}
   and get("/v1/status")[1]["wordpress"]["shown"] == 2, "empty list unpicks a whole site, other sites untouched")

# 全部显示的站点（wordpress.all_shown_sites）：不用勾选，后台也不能勾；开关每次请求现读
config["wordpress"]["all_shown_sites"] = ["journal"]
write_config()
ok([x["id"] for x in get("/v1/wordpress/posts?site=journal")[1]["items"]] == [187] and get("/v1/wordpress/posts/journal/187")[0] == 200
   and get("/v1/wordpress/posts?feed=1")[1]["items"] and all(x["site"] == "diary" for x in get("/v1/wordpress/posts?feed=1")[1]["items"])
   and get("/v1/status")[1]["wordpress"]["shown"] == 3, "all-shown site: every published post listed and has a page without picking; still not in the feed")
s, body, _ = get("/v1/admin/wordpress", token="adm")
ok(body["sites"][1] == {"site": "journal", "name": "建站手记", "feed": False, "all_shown": True} and body["sites"][0]["all_shown"] is False
   and [x["shown"] for x in body["items"] if x["site"] == "journal"] == [True], f"admin: site marked all_shown, its posts shown: {body['sites']}")
ok(put({"site": "journal", "ids": [187]}) == (400, {"error": "all_shown", "message": "站点 /journal 的文章全部显示，不用勾选"}), "can't pick on an all-shown site")
ok('<a href="/journal/187">' in get("/v1/wordpress/posts/diary/11650")[1]["html"], "links to its posts kept")

srv.shutdown()
backend.shutdown()
conn.close()
env.finish()
