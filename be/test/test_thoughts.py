"""测思想栏的知乎摘录：原文转纯文本、在原文里找摘录（只放宽空白），后台的挑回答、摘录页、保存，和首页读的接口。
用法：python3 be/test/test_thoughts.py（数据库用 PG 测试库）"""

import json, os, sys, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import Env

env = Env()
ok = env.ok
import api, store, thoughts

# 原文转纯文本：段落、<br>、图注各成一段，段内空白并成一个，零宽字和脚本去掉，实体解开
BODY = ('<p data-pid="a">事实证明，就是把银行的名字译成“渣打”也不耽搁挣钱；</p><p>反之，大清该亡它照样亡。</p>'
        '<figure><img src="x.jpg"><figcaption>图注</figcaption></figure>'
        '<p>English  words&nbsp;here<br>第二行​字<script>alert(1)</script></p>')
paras = thoughts.paragraphs(BODY)
ok(paras == ["事实证明，就是把银行的名字译成“渣打”也不耽搁挣钱；", "反之，大清该亡它照样亡。", "图注", "English words here", "第二行字"],
   f"paragraphs: {paras}")
ok(thoughts.paragraphs("") == [] and thoughts.paragraphs("<p> </p>") == [], "empty body has no paragraphs")

# 找摘录：跨段的换行写法不论，存原文里那一段；差一个字、跨段却没有空白、空的都不算
ok(thoughts.locate(BODY, "也不耽搁挣钱；\r\n\r\n反之，大清") == "也不耽搁挣钱；\n反之，大清", "spans paragraphs, keeps the original break")
ok(thoughts.locate(BODY, "  English words   here ") == "English words here", "whitespace relaxed")
ok(thoughts.locate(BODY, "words here\n第二行") == "words here\n第二行", "<br> is a break")
ok(thoughts.locate(BODY, "第二行字") == "第二行字", "zero-width chars are not characters")
ok(thoughts.locate(BODY, "也不耽误挣钱") is None, "one character off -> not found")
ok(thoughts.locate(BODY, "挣钱；反之") == "挣钱；\n反之", "joined across paragraphs without a break -> found, original break kept")
ok(thoughts.locate(BODY, "Englishwordshere") == "English words here", "missing spaces don't count either")
# 所有者真遇到的：原文一句一段，摘录连着写
LINES = "<p>五等程序员懂代码；</p><p>四等程序员懂工具；</p><p>三等程序员懂原理；</p><p>二等程序员懂需求；</p><p>一等程序员懂人性。</p>"
ok(thoughts.locate(LINES, "五等程序员懂代码；四等程序员懂工具；三等程序员懂原理；二等程序员懂需求；一等程序员懂人性。")
   == "五等程序员懂代码；\n四等程序员懂工具；\n三等程序员懂原理；\n二等程序员懂需求；\n一等程序员懂人性。", "one-clause-per-paragraph original")
ok(thoughts.verbatim(BODY, "也不耽搁挣钱；\n反之，大清") and not thoughts.verbatim(BODY, "也不耽搁挣钱；反之，大清")
   and not thoughts.verbatim(BODY, ""), "verbatim checks the stored passage exactly")
# 对不上时说清从哪个字开始
ok(thoughts.diverge(LINES, "五等程序员懂代码;四等") == "前 8 个字对得上（到「五等程序员懂代码」），往下摘录是「;四等」，原文这里是「；四等程序员懂工」",
   f"diverge points at the half-width semicolon: {thoughts.diverge(LINES, '五等程序员懂代码;四等')}")
ok(thoughts.diverge(LINES, "零等") == "第一个字「零」原文里就没有", "diverge at the first character")
ok("原文到头了" in thoughts.diverge(LINES, "懂人性。还有"), "diverge past the end")
ok(thoughts.locate(BODY, "") is None and thoughts.locate(BODY, " \n ") is None, "empty excerpt -> not found")
ok(thoughts.locate(BODY, "alert") is None, "script text is not part of the original")

conn = store.connect(init=True)
LONG = "长" * 1200


def add(id_, title, body, created, likes, favs, seen=2000, ctype="answer"):
    conn.execute(
        "INSERT INTO zhihu_contents (id, url, content_type, title, summary, created_at, like_count, comment_count,"
        " favorite_count, first_seen_at, last_seen_at, body, body_fetched_at) VALUES (%s, %s, %s, %s, 's', %s, %s, 0, %s, 0, %s, %s, %s)",
        (id_, f"https://www.zhihu.com/answer/{id_.split(':')[1]}", ctype, title, created, likes, favs, seen, body,
         1800000000 if body is not None else None))


add("answer:101", "银行的名字", BODY, 1700000100, 10, 1)
add("answer:102", "还没取全文", None, 1700000200, 500, 0)
add("answer:103", "删了的回答", "<p>已经删了</p>", 1700000300, 999, 99, seen=1000)
add("article:104", "一篇文章", "<p>文章正文</p>", 1700000400, 999, 99, ctype="article")
add("answer:105", "很长的回答 100%", f"<p>{LONG}</p>", 1700000050, 0, 0)
store.kv_set(conn, "zhihu:last_full_list_at", 2000)
conn.commit()

srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
os.makedirs(env.data / "secrets")
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + env.extra_schema("PROD_") + env.source_readonly())


sconn = store.connect_site("prod")


def saved_kv():
    sconn.rollback()
    return json.loads(store.kv_get(sconn, thoughts.KEY) or "null")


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


def put(items):
    return req("/v1/admin/thoughts", "adm", {"items": items})


# 还没存过
ok(req("/v1/thoughts/zhihu") == (200, {"items": []}), "nothing picked yet")
ok(req("/v1/admin/thoughts", "adm") == (200, {"items": []}), "admin list empty")
ok(req("/v1/admin/thoughts")[0] == 401 and req("/v1/admin/zhihu/answers")[0] == 401
   and req("/v1/admin/thoughts", "tok", {"items": []})[0] == 401, "read token can't touch the admin side")

# 挑回答：只有还在的回答，按热度（热度 0 的不列）、按日期或随机拣选，标题和正文都搜，% 当普通字
s, body = req("/v1/admin/zhihu/answers", "adm")
ok(s == 200 and [x["id"] for x in body["items"]] == ["answer:102", "answer:101"] and body["total"] == 2
   and body["next_offset"] is None, f"hot order, zero heat left out, no gone, no articles: {[x['id'] for x in body['items']]}")
ok(body["hot_weights"] == {"likes": 1, "favorites": 20}, f"list says how heat is counted: {body.get('hot_weights')}")
ok([x["id"] for x in req("/v1/admin/zhihu/answers?order=newest", "adm")[1]["items"]] == ["answer:102", "answer:101", "answer:105"],
   "newest order")
ok([x["id"] for x in req("/v1/admin/zhihu/answers?q=%E6%B8%A3%E6%89%93", "adm")[1]["items"]] == ["answer:101"], "search hits the body")
ok([x["id"] for x in req("/v1/admin/zhihu/answers?q=%E9%93%B6%E8%A1%8C", "adm")[1]["items"]] == ["answer:101"], "search hits the title")
ok([x["id"] for x in req("/v1/admin/zhihu/answers?order=newest&q=100%25", "adm")[1]["items"]] == ["answer:105"]
   and req("/v1/admin/zhihu/answers?order=newest&q=%25", "adm")[1]["total"] == 1, "% is literal")
p1 = req("/v1/admin/zhihu/answers?order=newest&limit=2", "adm")[1]
p2 = req(f"/v1/admin/zhihu/answers?order=newest&limit=2&offset={p1['next_offset']}", "adm")[1]
ok(p1["next_offset"] == 2 and [x["id"] for x in p2["items"]] == ["answer:105"] and p2["next_offset"] is None, "paging by offset")
ok(req("/v1/admin/zhihu/answers?order=x", "adm")[0] == 400, "bad order -> 400")
r1 = req("/v1/admin/zhihu/answers?order=random&seed=42", "adm")[1]
ok(sorted(x["id"] for x in r1["items"]) == ["answer:101", "answer:102", "answer:105"] and r1["total"] == 3,
   "random takes every live answer, zero heat included")
seeded = {tuple(x["id"] for x in req(f"/v1/admin/zhihu/answers?order=random&seed={n}", "adm")[1]["items"]) for n in range(1, 9)}
ok(all(tuple(x["id"] for x in req("/v1/admin/zhihu/answers?order=random&seed=42", "adm")[1]["items"]) == tuple(x["id"] for x in r1["items"])
       for _ in range(3)) and len(seeded) > 1, f"same seed same picks, other seeds differ: {len(seeded)} orders")
ok(req("/v1/admin/zhihu/answers?order=random&limit=1", "adm")[1]["items"][0]["id"] in ("answer:101", "answer:102", "answer:105"),
   "random without seed works")
ok(req("/v1/admin/zhihu/answers?order=random&seed=x", "adm")[0] == 400, "bad seed -> 400")

# 摘录页：原文一段一个，没取到全文是 null；不是回答的 404
s, a = req("/v1/admin/zhihu/answers/101", "adm")
ok(s == 200 and a["paragraphs"] == paras and a["excerpts"] == [] and a["title"] == "银行的名字", "answer page gives the plain text")
ok(req("/v1/admin/zhihu/answers/102", "adm")[1]["paragraphs"] is None, "no body yet -> null")
ok(req("/v1/admin/zhihu/answers/103", "adm")[1]["gone"] is True, "gone answers still readable")
ok(req("/v1/admin/zhihu/answers/104", "adm")[0] == 404 and req("/v1/admin/zhihu/answers/x1", "adm")[0] == 404, "non-answers -> 404")

# 保存：核不过的整张不收
s_, body_ = put([{"answer": "101", "text": "也不耽误挣钱"}])
ok(body_["error"] == "not_in_original" and "往下摘录是「误挣钱」" in body_["message"], f"not verbatim -> rejected with where: {body_}")
ok(put([{"answer": "102", "text": "x"}])[1]["error"] == "no_body", "no full text -> rejected")
ok(put([{"answer": "999", "text": "x"}])[1]["error"] == "unknown_answer", "unknown answer -> rejected")
ok(put([{"answer": "104", "text": "文章正文"}])[1]["error"] == "unknown_answer", "articles are not answers")
ok(put([{"answer": "abc", "text": "x"}])[1]["error"] == "bad_items" and put([{"answer": "101"}])[1]["error"] == "bad_items"
   and req("/v1/admin/thoughts", "adm", {"items": "x"})[1]["error"] == "bad_items", "bad shapes -> 400")
ok(put([{"answer": "105", "text": "长" * 1001}])[1]["error"] == "too_long" and put([{"answer": "105", "text": "长" * 1000}])[0] == 200,
   "1000 characters at most")
ok(put([{"answer": "101", "text": "反之，大清该亡"}, {"answer": "101", "text": " 反之，大清该亡 "}])[1]["error"] == "duplicate",
   "same passage twice -> rejected")
ok(saved_kv()[0]["text"] == "长" * 1000, "a rejected save changes nothing")

s, body = put([{"answer": "101", "text": "也不耽搁挣钱；\r\n\r\n反之，大清"}])
ok(s == 200 and [(x["answer"], x["text"], x["state"]) for x in body["items"]] == [("101", "也不耽搁挣钱；\n反之，大清", "ok")],
   f"saved as the original passage: {body}")
# 原样保留的不重核、不换加入时间；只差空白的还是同一条
store.kv_set(sconn, thoughts.KEY, json.dumps([{"answer": "101", "text": "也不耽搁挣钱；\n反之，大清", "added_at": 1}]))
s, body = put([{"answer": "101", "text": "也不耽搁挣钱； 反之，大清"}, {"answer": "103", "text": "已经删了"}, {"answer": "105", "text": "长长"}])
saved = saved_kv()
ok(s == 200 and saved[0]["added_at"] == 1 and saved[1]["added_at"] > 1, "unchanged entries keep their added time")
ok([x["state"] for x in body["items"]] == ["ok", "gone", "ok"], f"gone answers can stay but are marked: {[x['state'] for x in body['items']]}")
ok(req("/v1/admin/zhihu/answers/101", "adm")[1]["excerpts"] == ["也不耽搁挣钱；\n反之，大清"]
   and {x["id"]: x["picked"] for x in req("/v1/admin/zhihu/answers?order=newest", "adm")[1]["items"]} == {"answer:102": 0, "answer:101": 1, "answer:105": 1},
   "picked counts per answer")

# 首页读的：只给能放的，带标题、地址、发布时间，不带后台的字段
s, body = req("/v1/thoughts/zhihu")
ok(s == 200 and body["items"] == [
    {"id": "answer:101", "answer": "101", "full": False, "text": "也不耽搁挣钱；\n反之，大清", "title": "银行的名字",
     "url": "https://www.zhihu.com/answer/101", "created_at": api.iso(1700000100)},
    {"id": "answer:105", "answer": "105", "full": False, "text": "长长", "title": "很长的回答 100%",
     "url": "https://www.zhihu.com/answer/105", "created_at": api.iso(1700000050)}], f"public list: {body}")

# 原文变了、找不到这一段了：后台标出来，首页不放
conn.execute("UPDATE zhihu_contents SET body = '<p>改过了</p>' WHERE id = 'answer:101'")
conn.commit()
ok([x["state"] for x in req("/v1/admin/thoughts", "adm")[1]["items"]] == ["not_found", "gone", "ok"]
   and [x["answer"] for x in req("/v1/thoughts/zhihu")[1]["items"]] == ["105"], "excerpt no longer in the original -> hidden")
conn.execute("DELETE FROM zhihu_contents WHERE id = 'answer:105'")
conn.commit()
ok(req("/v1/admin/thoughts", "adm")[1]["items"][2]["state"] == "missing" and req("/v1/thoughts/zhihu")[1]["items"] == [],
   "answer missing from the source -> hidden")
# 全文选录：整篇原文放进去，只记回答号，不限字数
add("answer:106", "整篇", "<p>第一段</p><p>第二段" + "长" * 900 + "</p>", 1700000600, 5, 0)
add("answer:107", "只有图", '<figure><img src="x.jpg"></figure>', 1700000700, 5, 0)
add("answer:108", "太长的整篇", "<p>" + "长" * 1001 + "</p>", 1700000800, 5, 0)
conn.commit()
ok(put([{"answer": "107", "full": True}])[1]["error"] == "no_text", "full text of an image-only answer -> rejected")
s_, body_ = put([{"answer": "108", "full": True}])
ok(body_["error"] == "too_long" and "1001" in body_["message"], f"full text longer than max_chars -> rejected: {body_}")
a108 = req("/v1/admin/zhihu/answers/108", "adm")[1]
ok(a108["full_chars"] == 1001 and a108["full_allowed"] is False and req("/v1/admin/zhihu/answers/107", "adm")[1]["full_allowed"] is False,
   "answer page says when full text is not allowed")
ok(put([{"answer": "106", "full": "yes"}])[1]["error"] == "bad_items", "full must be true")
s_, body_ = put([{"answer": "106", "full": True}, {"answer": "106", "text": "第一段"}])
it = body_["items"][0] if s_ == 200 else {}
ok(s_ == 200 and it.get("full") is True and it.get("text") == "第一段\n第二段" + "长" * 900 and it.get("state") == "ok"
   and body_["items"][1]["full"] is False, f"full text saved alongside an excerpt of the same answer: {s_}")
ok(saved_kv()[0] == {"answer": "106", "full": True, "added_at": saved_kv()[0]["added_at"]}, "full entry stores no text")
ok(put([{"answer": "106", "full": True}, {"answer": "106", "full": True}])[1]["message"] == "这篇已经全文选录了", "full twice -> duplicate")
first = saved_kv()[0]["added_at"]
store.kv_set(sconn, thoughts.KEY, json.dumps([{"answer": "106", "full": True, "added_at": 7}]))
put([{"answer": "106", "full": True}, {"answer": "106", "text": "第一段"}])
ok(saved_kv()[0]["added_at"] == 7, "kept full entry keeps its added time")
pub = [x for x in req("/v1/thoughts/zhihu")[1]["items"] if x["answer"] == "106"]
ok([x["full"] for x in pub] == [True, False] and pub[0]["text"].startswith("第一段\n第二段"), "public list gives the whole text")
a = req("/v1/admin/zhihu/answers/106", "adm")[1]
ok(a["full_picked"] is True and a["excerpts"] == ["第一段"] and a["full_allowed"] is True and a["full_chars"] == 907,
   "answer page knows it is fully picked")
row = {x["id"]: x for x in req("/v1/admin/zhihu/answers?q=%E6%95%B4%E7%AF%87", "adm")[1]["items"]}["answer:106"]
ok(row["picked_full"] is True and row["picked"] == 1, "answer list: picked_full and partial count")
ok(put([{"answer": "108", "text": "长" * 1001}])[1]["error"] == "too_long", "too long excerpt -> rejected")

ok(put([])[0] == 200 and req("/v1/admin/thoughts", "adm")[1]["items"] == [], "empty list clears")

srv.shutdown()
sconn.close()
conn.close()
env.finish()
