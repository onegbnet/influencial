"""测发射（emit.py）：输出排成帖子正文、挑附件图、链接补全、超限拒发，以及经本机起的假中枢传图和发帖。不联网、不连数据库。
用法：python3 be/test/test_emit.py"""

import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import emit

failed = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        failed.append(msg)


def out(*items):
    return {"type": ["OrderedCollection", "Output"], "key": "k", "orderedItems": list(items), "totalItems": len(items)}


def item(platform, raw="1", **fields):
    return {"id": f"https://example.org/items/{platform}/{raw}", "type": "Note", "platform": platform, "url": f"/to/{platform}/{raw}", **fields}


def refused(*args):
    try:
        emit.compose(*args)
    except emit.EmitError:
        return True
    return False


SITE = "https://site.example.org"
repo = item("github.repo", type="Repository", name="my<app>", summary="示例 & 仓库", recent=[{"summary": "第一笔"}, {"summary": "第二笔"}])
p = emit.compose(out(repo), SITE, "看看这个\n第二段")
ok(p["content"] == "<p>看看这个</p><p>第二段</p><p><strong>my&lt;app&gt;</strong></p><p>示例 &amp; 仓库</p>"
   "<ul><li>第一笔</li><li>第二笔</li></ul>"
   '<p><a href="https://site.example.org/to/github.repo/1">site.example.org/to/github.repo/1</a></p>', f"comment, title, summary, commits, link: {p['content']}")
ok(p["images"] == [] and p["output"]["orderedItems"][0]["url"] == SITE + "/to/github.repo/1", "no image; links in the carried output are absolute")
ok(repo["url"] == "/to/github.repo/1", "the input is left alone")

quote = item("zhihu.excerpt", type=["Note", "schema:Quotation"], name="问题", mediaType="text/plain", content="第一段\n第二段")
ok("<p><strong>问题</strong></p><blockquote><p>第一段</p><p>第二段</p></blockquote>" in emit.compose(out(quote), SITE)["content"], "excerpt is quoted")
weibo = item("weibo.quote", content='一句 &amp; 话<br/><img alt="[笑]" src="x"> <a data-url="y">卡片</a><a href="z">#话题#</a>')
ok(emit.compose(out(weibo), SITE)["content"].startswith("<p>一句 &amp; 话</p><p>[笑]  #话题#</p>"), f"weibo html cleaned: {emit.compose(out(weibo), SITE)['content']}")
ok("[图片]" not in emit.compose(out(item("zhihu.answer", name="标题", summary="摘要[图片]")), SITE)["content"], "placeholders dropped")
ok(not re.search(r">\s+<", p["content"]), "no whitespace between tags")

photo = item("piwigo.photo", "1234", name="鸭川", image={"type": "Image", "url": "/image/1234/z"})
video = item("video.work", variant=[{"image": {"type": "Image", "url": [{"href": "/img/a/320", "width": 320}, {"href": "/img/a/960", "width": 960}]}}])
work = item("douban.work", name="书", image={"type": "Image", "url": "/img/cover"},
            attachment=[{"type": "Image", "url": "/img/photo", "name": "题注"}, {"type": "Link", "href": "/to/work/1"}])
ok([i["url"] for i in emit.compose(out(photo, video, work), SITE)["images"]]
   == [SITE + "/image/1234", SITE + "/img/a/960", SITE + "/img/cover", SITE + "/img/photo"], "images: own photo at full size, widest cover, extra picture")
ok(len(emit.compose(out(*[item("piwigo.photo", str(n), image=photo["image"]) for n in range(6)]), SITE)["images"]) == 4, "at most four images")

long = item("zhihu.excerpt", content="字" * 20000)
ok(len(emit.compose(out(long), SITE)["content"]) < 6200 and "…" in emit.compose(out(long), SITE)["content"], "long text is cut")
ok(refused(out(long), SITE, "评" * 5000), "over the post limit -> refused")
ok(refused(out(item("instagram.post", region={"deny": ["CN"]})), SITE), "region-limited item -> refused")
ok(refused(out(), SITE), "nothing to say -> refused")

# 经假中枢传图、发帖
seen = []


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, ctype, data):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply("image/png", b"PNGDATA")

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        seen.append((self.path, self.headers["Authorization"], body))
        answer = {"id": f"m{len(seen)}"} if self.path == "/api/v2/media" else {"url": "https://hub.example/p/1"}
        self.reply("application/json", json.dumps(answer).encode())


srv = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"
post = emit.compose(out(photo), base)
sent = emit.publish(post, base + "/", "tok", "zh")
ok(sent["url"] == "https://hub.example/p/1" and [s[0] for s in seen] == ["/api/v2/media", "/api/influencial/v1/publish"]
   and all(s[1] == "Bearer tok" for s in seen), f"upload then publish: {[s[0] for s in seen]}")
ok(b"PNGDATA" in seen[0][2] and "鸭川".encode() in seen[0][2], "image bytes and alt text uploaded")
body = json.loads(seen[1][2])
ok(body["media_ids"] == ["m1"] and body["language"] == "zh" and body["content"] == post["content"] and body["output"] == post["output"], "publish body")
seen.clear()
try:
    emit.publish({**post, "output": {"x": "字" * 30000}}, base, "tok")
    ok(False, "oversized post refused")
except emit.EmitError:
    ok(not seen, "oversized post refused before anything is uploaded")
srv.shutdown()

sys.exit(1 if failed else 0)
