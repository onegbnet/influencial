"""测 HTTP API：鉴权、列表筛选和翻页、详情、状态、ETag。用法：python3 be/test/test_api.py（数据库用 PG 测试库）"""

import json, os, sys, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import Env

env = Env()
ok = env.ok
import api, store

conn = store.connect(init=True)
types = ["answer", "article", "pin", "zvideo", "question"]
for i in range(130):
    t = types[i % 5]
    conn.execute(
        "INSERT INTO zhihu_contents (id, url, content_type, title, summary, created_at, like_count, comment_count,"
        " favorite_count, first_seen_at, last_seen_at, body, body_fetched_at)"
        " VALUES (%s, %s, %s, %s, 's', %s, %s, %s, %s, 0, %s, %s, %s)",
        (f"{t}:{i}", f"https://www.zhihu.com/x/{i}", t, f"标题{i}", 1700000000 + i // 2, i % 7, (i * 5) % 13 if i % 4 else 0, (i * 3) % 11,
         2000 if i < 120 else 1000, "<p>正文</p>" if i % 3 == 0 else None, 1800000000 if i % 3 == 0 else None),
    )
store.kv_set(conn, "zhihu:last_full_list_at", 2000)  # 后 10 条 last_seen_at=1000，算已删
conn.commit()

srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"

def get(path, token="tok", headers=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, headers=h), timeout=10) as r:
            return r.status, json.loads(r.read() or b"null"), r.headers
    except urllib.error.HTTPError as e:
        body = e.read()
        return e.code, json.loads(body) if body else None, e.headers

# 鉴权
ok(get("/v1/health", token=None)[0] == 200, "health needs no token")
ok(get("/v1/status")[0:2] == (503, {"error": "token_not_configured", "message": ""}), "no token configured -> 503")
os.makedirs(env.data / "secrets")
HANDLE = env.extra_schema("PROD_")
HANDLE += env.source_readonly()
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\n" + HANDLE)
ok(get("/v1/status", token=None)[0] == 401, "missing token -> 401")
ok(get("/v1/status", token="wrong")[0] == 401, "wrong token -> 401")

# 列表：默认不含已删，按新到旧
s, body, h = get("/v1/zhihu/contents?limit=500")
ok(s == 200 and body["total"] == 120 and len(body["items"]) == 120 and body["next_cursor"] is None, f"list total={body['total']}")
it = body["items"][0]
ok(set(it) == {"id", "type", "url", "title", "summary", "created_at", "like_count", "comment_count", "favorite_count",
               "has_body", "gone"} and "body" not in it, f"list item fields: {sorted(it)}")
ok(it["created_at"].endswith("Z") and it["gone"] is False, f"iso time and gone flag: {it['created_at']}")
dates = [x["created_at"] for x in body["items"]]
ok(dates == sorted(dates, reverse=True), "newest first")
ok(get("/v1/zhihu/contents?include_gone=1&limit=1")[1]["total"] == 130, "include_gone counts deleted too")

# 翻页：每页 7 条走完，不漏不重，和一次取全的结果一致
for order in ("newest", "oldest", "most_liked"):
    seen, cur = [], None
    while True:
        s, page, _ = get(f"/v1/zhihu/contents?limit=7&order={order}" + (f"&cursor={cur}" if cur else ""))
        seen += [x["id"] for x in page["items"]]
        cur = page["next_cursor"]
        if not cur:
            break
    whole = [x["id"] for x in get(f"/v1/zhihu/contents?limit=500&order={order}")[1]["items"]]
    ok(seen == whole and len(set(seen)) == 120, f"paging {order}: {len(seen)} items, unique {len(set(seen))}")
likes = [x["like_count"] for x in get("/v1/zhihu/contents?limit=500&order=most_liked")[1]["items"]]
ok(likes == sorted(likes, reverse=True), "most_liked sorted")

# 筛选
s, body, _ = get("/v1/zhihu/contents?type=article,pin&limit=500")
ok({x["type"] for x in body["items"]} == {"article", "pin"} and body["total"] == 48, f"type filter total={body['total']}")
ok(get("/v1/zhihu/contents?type=article&type=pin")[1]["total"] == 48, "repeated type param")
ok(get("/v1/zhihu/contents?type=video")[0] == 400, "bad type -> 400")
ok(get("/v1/zhihu/contents?limit=0")[0] == 400 and get("/v1/zhihu/contents?limit=501")[0] == 400, "bad limit -> 400")
ok(get("/v1/zhihu/contents?order=random")[0] == 400, "bad order -> 400")
cur = get("/v1/zhihu/contents?limit=1")[1]["next_cursor"]
ok(get(f"/v1/zhihu/contents?order=oldest&cursor={cur}")[0] == 400, "cursor from another order -> 400")
ok(get("/v1/zhihu/contents?cursor=@@@")[0] == 400, "garbage cursor -> 400")

# 首页用的知乎回答（items.py 的 zhihu.answer，/v1/home 挑的就是它）：已删的不算；热度按 config.json 的权重算，改了下一次请求就用新的；
# 权重写错了宁可报错（/v1/home 回 500），不悄悄按别的算，也拼不进 SQL
import common, items
items.CACHE_SECONDS = 0
common.CONFIG_FILE = env.data / "config.json"
def set_weights(w):
    c = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "config.example.json")))
    c["zhihu"]["hot_weights"] = w
    json.dump(c, open(common.CONFIG_FILE, "w"))
rows = {r["id"].split(":")[1]: r for r in conn.execute(
    "SELECT id, like_count, favorite_count, comment_count FROM zhihu_contents WHERE content_type = 'answer' AND last_seen_at >= 2000").fetchall()}
def answers():
    return {x["id"].rsplit("/", 1)[1]: x for x in items.load(conn, None, "zhihu.answer")}
set_weights({"likes": 1, "favorites": 20})
got = answers()
ok(set(got) == set(rows) and all(got[k]["heat"] == r["like_count"] + 20 * r["favorite_count"] for k, r in rows.items()),
   f"zhihu answers: live ones only ({len(got)}), heat = likes + 20 x favorites")
set_weights({"favorites": 1})
ok(all(answers()[k]["heat"] == r["favorite_count"] for k, r in rows.items()), "changed weights in config.json apply on the next request")
set_weights({"votes": 1})
ok(get("/v1/home?section=updates")[0] == 500, "unknown weight name -> error, not silently wrong")
set_weights({"likes": "1; DROP TABLE kv"})
ok(get("/v1/home?section=updates")[0] == 500 and store.kv_get(conn, "zhihu:last_full_list_at") == "2000", "non-numeric weight rejected")
set_weights({"likes": 1, "favorites": 20})

# 详情
s, d, _ = get("/v1/zhihu/contents/answer/0")
ok(s == 200 and d["body"] == "<p>正文</p>" and d["has_body"] and d["body_fetched_at"].endswith("Z"), "detail with body")
s, d, _ = get("/v1/zhihu/contents/pin/2")
ok(s == 200 and d["body"] is None and d["has_body"] is False, "detail without body")
ok(get("/v1/zhihu/contents/answer/99999")[0] == 404, "missing item -> 404")
ok(get("/v1/zhihu/contents/video/1")[0] == 404, "unknown type path -> 404")
ok(get("/v1/nope")[0] == 404, "unknown path -> 404")
ok(get("/v1/zhihu/contents/answer/125")[1]["gone"] is True, "deleted item still readable, marked gone")

# 状态
s, st, _ = get("/v1/status")
ok(s == 200 and st["zhihu"]["total"] == 120 and st["zhihu"]["gone"] == 10 and sum(st["zhihu"]["by_type"].values()) == 120,
   f"status: {st['zhihu']}")

# ETag：带上次的 ETag 再问，回 304
s, _, h = get("/v1/zhihu/contents?limit=3")
etag = h["ETag"]
ok(h["Cache-Control"] == "private, max-age=300" and etag, "cache headers")
ok(get("/v1/zhihu/contents?limit=3", headers={"If-None-Match": etag})[0] == 304, "If-None-Match -> 304")
ok(get("/v1/status", token=None)[2]["Cache-Control"] == "no-store", "errors not cached")

# HEAD 按 GET 处理，不发正文
with urllib.request.urlopen(urllib.request.Request(base + "/v1/health", method="HEAD"), timeout=10) as r:
    ok(r.status == 200 and r.read() == b"" and int(r.headers["Content-Length"]) > 0, "HEAD health -> 200, no body")

# 微博
for i in range(12):
    conn.execute("INSERT INTO weibo_posts (id, text, created_at, comment_count, repost_count, like_count, is_quote, raw, imported_at)"
                 " VALUES (%s, %s, %s, 0, %s, %s, %s, '{}', 0)", (f"W{i:08d}", f"<b>语录</b>{i}", 1600000000 + i, i, i * 2, i % 3 == 0))
conn.commit()
wb = items.load(conn, None, "weibo.quote")
ok(len(wb) == 4 and all(int(x["id"][-1]) % 3 == 0 for x in wb) and wb[0]["url"] == f"/to/weibo/{wb[0]['id'].rsplit('/', 1)[1]}"
   and wb[0]["content"].startswith("<b>语录</b>") and wb[0]["published"].endswith("Z"), "weibo: only the quotes go to the homepage, text as stored")
ok(get("/v1/status")[1]["weibo"] == {"total": 12, "quotes": 4}, "status has weibo counts")

# 预览站的令牌读的是同一个数据源；它自己的库没配时状态回 503，内容照读
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_PREVIEW_API_TOKEN=ptok\n" + HANDLE)
ok(get("/v1/zhihu/contents?limit=500", token="ptok")[1] == get("/v1/zhihu/contents?limit=500")[1]
   and get("/v1/zhihu/contents/answer/0", token="ptok")[1] == get("/v1/zhihu/contents/answer/0")[1],
   "preview token reads the same content")
ok(get("/v1/status", token="ptok")[0:2] == (503, {"error": "site_db_not_configured", "message": "preview 站点的库还没配"})
   and get("/v1/douban/works", token="ptok")[0] == 503, "preview site db not configured -> 503 on status and works")
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_PREVIEW_API_TOKEN=tok\n" + HANDLE)
ok(get("/v1/zhihu/contents?limit=1")[0:2] == (503, {"error": "token_misconfigured", "message": "两个站点的令牌不能相同"}),
   "same token for both sites -> refused, not silently prod")
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_PREVIEW_API_TOKEN=ptok\n" + HANDLE)
store.set_status(conn, "zhihu", "ok", "列表 130 条", items=130)
ok(get("/v1/status")[1]["jobs"]["zhihu"] | {"at": 0, "last_ok": 0} == {"state": "ok", "message": "列表 130 条", "items": 130, "at": 0, "last_ok": 0},
   "status carries job statuses from the data source kv")

# 首页现场选取：每次都不一样，不给缓存头；不认识的栏目 404；预览站的库没配就 503
code, body, headers = get("/v1/home?region=CN")
ok(code == 200 and [o["key"] for o in body["outputs"]][-2:] == ["works", "interests"] and body["@context"][0] == "https://www.w3.org/ns/activitystreams"
   and "ETag" not in headers and headers.get("Cache-Control") == "no-store", f"home: {code} {headers.get('Cache-Control')}")
ok(get("/v1/home?section=nope")[0] == 404 and get("/v1/home?section=interests")[0] == 200, "home: unknown section 404, known section 200")
ok(get("/v1/home", token="ptok")[0] == 503, "home: preview site db not configured -> 503")

# 中枢发布的词表：只有我们自己的词，命名空间是 one.gb.net/ns#
code, old, _ = get("/v1/one/context")
ok(code == 200 and old["@context"]["one"] == "https://example.org/ns#" and old["@context"]["platform"] == "one:platform"
   and "influencial" not in json.dumps(old), f"transitional old context for a hub not yet redeployed: {code}")
code, body, headers = get("/v1/vocab/context")
ok(code == 200 and body["@context"]["influencial"] == "https://w3id.org/influencial/ns#" and body["@context"]["platform"] == "influencial:platform"
   and "https://www.w3.org/ns/activitystreams" not in json.dumps(body), f"one context: {code}")

srv.shutdown()
conn.close()
env.finish()
