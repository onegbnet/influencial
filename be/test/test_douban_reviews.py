"""用假的豆瓣接口测 douban_reviews.run 的几种情况、首页用的条目和 API 的评论接口，不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_douban_reviews.py"""

import json, os, sys, urllib.error, urllib.request
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
json.dump(config, open(common.CONFIG_FILE, "w"))
import itertools
import api, douban, douban_reviews, store
douban_reviews.PAUSE = 0
# 几轮在同一秒里就跑完了，删没删靠时间先后，给一个每次都往前走的时钟。
douban_reviews.now = itertools.count(1_800_000_000, 10).__next__


def review(i, kind, useful, created="2016-04-16 02:33:11", edit=None):
    return {"id": str(9000 + i), "url": f"https://{kind}.douban.com/review/{9000 + i}/", "title": f"评{i}",
            "abstract": f"摘要{i}", "create_time": created, "edit_time": edit, "useful_count": useful,
            "comments_count": i, "rating": {"value": 5, "max": 5},
            "subject": {"id": str(100 + i), "title": f"条目{i}", "type": kind}}


# 每类评论在豆瓣上的样子：列表里的条目；hidden 是不公开的篇数（算在总数里、占翻页的位置，但不返回）。
reviews = {
    "book": [review(i, "book", useful=i * 2) for i in range(1, 4)],
    "movie": [review(i, "movie", useful=0 if i == 5 else i, created="2008-10-05 18:49:51") for i in range(4, 7)],
    "music": [review(7, "music", useful=1)],
}
hidden = {"movie": 1}
broken_list = set()     # 列表取失败的类型
broken_review = set()   # 全文取失败的评论号
calls = []


def fake_get(url, referer=None, limit=1 << 20):
    calls.append((url, referer))
    u = urlparse(url)
    if "/reviews" in u.path:
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        kind, start, count = q["type"], int(q["start"]), int(q["count"])
        if kind in broken_list:
            raise douban.FetchError(f"HTTP 500：{url}")
        # 不公开的那篇占着第一个位置：每页都少给一篇的样子，和真接口一样只能按请求的条数往后翻。
        slots = [None] * hidden.get(kind, 0) + reviews[kind]
        page = [r for r in slots[start:start + count] if r]
        return json.dumps({"start": start, "count": count, "total": len(slots), "reviews": page}).encode()
    rid = u.path.rsplit("/", 1)[-1]
    if rid in broken_review:
        raise douban.FetchError(f"HTTP 500：{url}")
    r = next(r for rs in reviews.values() for r in rs if r["id"] == rid)
    return json.dumps({**r, "content": f"<p>全文{rid} {r['edit_time']}</p>"}).encode()


douban._get = fake_get
conn = store.connect(init=True)
def status(): return store.job_statuses(conn)["douban_reviews"]
def lists(): return [c for c in calls if "/reviews" in c[0]]
def contents(): return [c for c in calls if "/v2/review/" in c[0]]

# 1 正常：三类都翻完，不公开的不算，全文逐篇取，都带 m.douban.com 的来源页
douban_reviews.PAGE = 2
r = douban_reviews.run(conn)
rows = conn.execute("SELECT id, kind, created_at, rating, useful_count, subject_title, content FROM douban_reviews ORDER BY id").fetchall()
ok(r is None and status()["state"] == "ok" and status()["reviews"] == 7 and status()["hidden"] == 1,
   f"run ok: r={r} {status()['message']}")
ok("书评 3、影评 3、乐评 1" in status()["message"] and "另有 1 篇豆瓣不公开" in status()["message"], f"message: {status()['message']}")
ok([x["id"] for x in rows] == [str(9000 + i) for i in range(1, 8)], f"all public reviews stored across pages: {[x['id'] for x in rows]}")
ok([x["kind"] for x in rows] == ["book"] * 3 + ["movie"] * 3 + ["music"], "kind from the list it came from")
ok(rows[0]["created_at"] == 1460745191 and rows[0]["rating"] == 5 and rows[0]["subject_title"] == "条目1",
   f"fields: {rows[0]['created_at']} {rows[0]['rating']} {rows[0]['subject_title']}")
ok(all(x["content"] and x["content"].startswith("<p>全文") for x in rows), "contents stored")
ok(all(ref == "https://m.douban.com/" for _, ref in calls), "every request has the m.douban.com referer")
ok("/user/owner/reviews" in lists()[0][0] and len(contents()) == 7, f"user from config; 7 contents: {len(contents())}")
ok(sum("type=movie" in u for u, _ in lists()) == 2, "movie: 4 slots with page size 2 -> 2 pages, paged by request size")

# 2 再跑一轮：没改过的不重取全文
calls.clear()
douban_reviews.run(conn)
ok(len(contents()) == 0, f"second run: no content refetch ({contents()})")

# 3 豆瓣上改过一篇：只重取那一篇
reviews["book"][0] = {**reviews["book"][0], "edit_time": "2020-01-01 00:00:00", "useful_count": 50}
calls.clear()
douban_reviews.run(conn)
row = conn.execute("SELECT content, useful_count FROM douban_reviews WHERE id = '9001'").fetchone()
ok([u.rsplit("/", 1)[-1] for u, _ in contents()] == ["9001"] and "2020-01-01" in row["content"] and row["useful_count"] == 50,
   f"edited review refetched: {contents()} {row}")

# 4 一类列表取失败：报错、过一会儿重试，不算取过全量（没取到的不当成删了）
broken_list = {"music"}
before = store.kv_get(conn, "douban_reviews:last_full_list_at")
r = douban_reviews.run(conn)
ok(r == douban_reviews.RETRY and status()["state"] == "error" and store.kv_get(conn, "douban_reviews:last_full_list_at") == before,
   f"list failure: r={r} {status()['message']}")
broken_list = set()

# 5 一篇删了（或改成不公开）；一篇新的全文取不到：其余照常，过一会儿重试
reviews["book"] = reviews["book"][1:] + [review(8, "book", useful=3)]
broken_review = {"9008"}
r = douban_reviews.run(conn)
ok(r == douban_reviews.RETRY and status()["contents_missing"] == 1 and "1 篇全文没取到" in status()["message"],
   f"content failure: r={r} {status()['message']}")
broken_review = set()
r = douban_reviews.run(conn)
ok(r is None and status()["contents_missing"] == 0, f"content retried: r={r}")

# API
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
os.makedirs(env.data / "secrets", exist_ok=True)
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\n" + env.extra_schema("PROD_") + env.source_readonly())


def get(path, token="tok"):
    h = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, headers=h), timeout=10) as resp:
            return resp.status, json.loads(resp.read()), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), e.headers


# 首页动态栏豆瓣那一格用的条目（items.py 的 douban.review）：已删的不算，分类是书影音，评的条目放在 itemReviewed
import items
items.CACHE_SECONDS = 0
got = {i["id"].rsplit("/", 1)[1]: i for i in items.load(conn, None, "douban.review")}
ok(sorted(got) == ["9002", "9003", "9004", "9005", "9006", "9007", "9008"], f"homepage items: deleted one excluded: {sorted(got)}")
x = got["9008"]
ok(x["platform"] == "douban.review" and x["url"] == "/to/douban/review/9008" and x["name"] == "评8" and x["summary"] == "摘要8"
   and x["category"] in ("book", "movie", "music") and x["itemReviewed"] == {"name": "条目8", "category": x["category"]} and x["published"].endswith("Z"),
   f"homepage item fields: {x}")

s, one, h = get("/v1/douban/reviews/9008")
ok(s == 200 and one["content"].startswith("<p>全文9008") and one["gone"] is False and "ETag" in h, f"single with content: {s}")
s, one, _ = get("/v1/douban/reviews/9001")
ok(s == 200 and one["gone"] is True, "deleted review still readable, gone")
ok(get("/v1/douban/reviews/1")[0] == 404, "unknown review -> 404")
st = get("/v1/status")[1]
ok(st["douban_reviews"] == {"total": 7, "with_content": 7}, f"status: {st['douban_reviews']}")

srv.shutdown()
conn.close()
env.finish()
