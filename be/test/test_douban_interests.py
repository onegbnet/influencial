"""用假的豆瓣接口测 douban_interests.run：翻页、存库、下封面、被拒绝就停、回少了再取、卡住的页跳过、删了的标记，
不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_douban_interests.py"""

import itertools, json, os, struct, sys
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["douban_interests"].update({"types": ["movie", "book"], "pause_seconds": 0})
json.dump(config, open(common.CONFIG_FILE, "w"))
import douban, douban_interests, store
douban.PAUSE = 0
douban_interests.now = itertools.count(1_800_000_000, 10).__next__


def jpeg(w, h):
    """最小的、能认出尺寸的 JPEG 头（SOI + SOF0）。"""
    return b"\xff\xd8" + b"\xff\xc0" + struct.pack(">HBHH", 11, 8, h, w) + b"\x00" * 6


def mark(i, kind, status, subtype=None, rating=None):
    return {"id": 5000 + i, "status": status, "create_time": "2026-11-20 14:13:46", "comment": f"短评{i}",
            "tags": ["电影"], "rating": {"value": rating, "max": 5} if rating else None,
            "subject": {"id": str(100 + i), "title": f"条目{i}", "type": kind, "subtype": subtype or kind, "year": "2017",
                        "url": f"https://{kind}.douban.com/subject/{100 + i}/",
                        "pic": {"large": f"https://img3.doubanio.com/view/photo/m_ratio_poster/public/p{i}.jpg"}}}


marks = {
    ("movie", "mark"): [],
    ("movie", "doing"): [mark(1, "movie", "doing", "tv")],
    ("movie", "done"): [mark(i, "movie", "done", rating=4) for i in range(2, 7)],
    ("book", "mark"): [mark(7, "book", "mark")],
    ("book", "doing"): [],
    ("book", "done"): [mark(8, "book", "done", rating=5)],
}
refuse_list = set()     # 这几种列表回 418
truncate = {}           # 列表地址 -> 还要截断几次（模拟响应传到一半断开）
refuse_cover = set()    # 这几张封面回 403
hidden = set()          # 豆瓣固定不给的标记号（算在总数里，列表里没有）
partial = {}            # 列表地址 -> 还要只回第一条几次（模拟一页只回一部分）
down = set()            # 这几种列表连不上
calls = []


def fake_get(url, referer=None, limit=1 << 20, cookies=None):
    calls.append((url, referer))
    u = urlparse(url)
    if "/interests" in u.path:
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        key, start, count = (q["type"], q["status"]), int(q["start"]), int(q["count"])
        if key in refuse_list:
            raise douban.FetchError(f"HTTP 418：{url}")
        if key in down:
            raise douban.FetchError(f"连不上：{url}（timed out）")
        rows = marks[key]
        page = [m for m in rows[start:start + count] if m["id"] not in hidden]
        if partial.get(url, 0) > 0:
            partial[url] -= 1
            page = page[:1]
        body = json.dumps({"start": start, "count": count, "total": len(rows), "interests": page}).encode()
        if truncate.get(url, 0) > 0:
            truncate[url] -= 1
            return body[:len(body) // 2]
        return body
    name = u.path.rsplit("/", 1)[-1]
    if name in refuse_cover:
        raise douban.FetchError(f"HTTP 403：{url}")
    return jpeg(270, 400)


douban._get = fake_get
conn = store.connect(init=True)
def status(): return store.job_statuses(conn)["douban_interests"]
def lists(): return [c for c in calls if "/interests" in c[0]]
def covers(): return [c for c in calls if "doubanio" in c[0]]

# 1 正常：两类三种都翻完，分页按请求的条数，封面带对应子域的来源页
douban_interests.PAGE = 2
r = douban_interests.run(conn)
rows = conn.execute("SELECT id, kind, subtype, status, rating, comment, tags, cover_width, cover_height FROM douban_interests ORDER BY id").fetchall()
ok(r is None and status()["state"] == "ok" and status()["interests"] == 8, f"run ok: r={r} {status()['message']}")
ok("影视（想 0、在 1、过 5）" in status()["message"] and "书（想 1、在 0、过 1）" in status()["message"], f"message: {status()['message']}")
ok([x["id"] for x in rows] == [str(5000 + i) for i in range(1, 9)], f"all stored: {[x['id'] for x in rows]}")
ok(rows[0]["subtype"] == "tv" and rows[0]["status"] == "doing" and rows[1]["rating"] == 4 and rows[0]["rating"] is None,
   f"fields: {rows[0]['subtype']} {rows[0]['status']} {rows[1]['rating']} {rows[0]['rating']}")
ok(rows[1]["comment"] == "短评2" and rows[1]["tags"] == ["电影"], "comment and tags kept")
ok(sum("status=done" in u and "type=movie" in u for u, _ in lists()) == 3, "5 marks with page size 2 -> 3 pages")
ok(all(ref == "https://m.douban.com/" for u, ref in lists()) and "/user/owner/interests" in lists()[0][0], "list referer and user")
ok(len(covers()) == 8 and all(x["cover_width"] == 270 and x["cover_height"] == 400 for x in rows), "covers stored with size")
ok(dict((u.rsplit("/", 1)[-1], ref) for u, ref in covers())["p7.jpg"] == "https://book.douban.com/", "book cover uses book referer")

# 2 再跑一轮：封面不重下
calls.clear()
douban_interests.run(conn)
ok(len(covers()) == 0, f"second run: no cover refetch ({covers()})")

# 3 列表被拒绝：整轮停下、不算取过全量、等常规间隔（不返回重试时间），拒绝之后不再发请求
refuse_list = {("movie", "done")}
before = store.kv_get(conn, "douban_interests:last_full_list_at")
calls.clear()
r = douban_interests.run(conn)
ok(r is None and status()["state"] == "error" and "拒绝" in status()["message"], f"refused: r={r} {status()['message']}")
ok(store.kv_get(conn, "douban_interests:last_full_list_at") == before, "refused round does not count as a full list")
ok(lists()[-1][0].find("status=done") > 0 and not any("type=book" in u for u, _ in lists()), "no request after the refusal")
refuse_list = set()

# 4 豆瓣换了封面，有一张被拒绝：下到它就停下，剩下的下一轮
marks[("movie", "done")] = [{**m, "subject": {**m["subject"], "pic": {"large": m["subject"]["pic"]["large"].replace(".jpg", "b.jpg")}}}
                            for m in marks[("movie", "done")]]
refuse_cover = {"p4b.jpg"}
calls.clear()
douban_interests.run(conn)
got = [u.rsplit("/", 1)[-1] for u, _ in covers()]
ok("p4b.jpg" in got and got[-1] == "p4b.jpg" and status()["covers_missing"] >= 1 and "豆瓣拒绝了" in status()["message"],
   f"cover refused stops the covers: {got} {status()['message']}")
refuse_cover = set()
douban_interests.run(conn)
ok(status()["covers_missing"] == 0, "remaining covers fetched next round")

# 5 响应传到一半断了：同一页再取一次就好；连着两次都断，跳过这一页接着翻，这一轮不算取过全量、等常规间隔
page2 = "https://m.douban.com/rexxar/api/v2/user/owner/interests?type=movie&status=done&start=2&count=2"
page3 = page2.replace("start=2", "start=4")
truncate[page2] = 1
calls.clear()
r = douban_interests.run(conn)
ok(r is None and status()["state"] == "ok" and [u for u, _ in lists()].count(page2) == 2, f"truncated once: refetched, r={r}")
before = store.kv_get(conn, "douban_interests:last_full_list_at")
truncate[page2] = 2
calls.clear()
r = douban_interests.run(conn)
ok(r is None and status()["state"] == "error" and "影视「过」第 3–4 条" in status()["message"] and "不是 JSON" in status()["message"],
   f"truncated twice: page skipped, r={r} {status()['message']}")
ok(page3 in [u for u, _ in lists()] and any("type=book" in u for u, _ in lists()), "went on after the skipped page")
ok(store.kv_get(conn, "douban_interests:last_full_list_at") == before and status()["interests"] == 6,
   f"skipped page: not a full list, the rest stored ({status()['interests']})")
truncate.clear()

# 6 一页回少了：停一下同一页再取一次、两次合起来；豆瓣固定不给的算「不给」，这一轮照样算取全
partial[page2] = 1
calls.clear()
r = douban_interests.run(conn)
ok(r is None and status()["state"] == "ok" and status()["interests"] == 8 and "不给" not in status()["message"]
   and [u for u, _ in lists()].count(page2) == 2, f"partial page refetched: r={r} {status()['message']}")
hidden = {5004}  # 在影视「过」的第 3 条，落在 page2
calls.clear()
r = douban_interests.run(conn)
ok(r is None and status()["state"] == "ok" and "另有 1 条豆瓣不给" in status()["message"] and status()["hidden"] == 1
   and [u for u, _ in lists()].count(page2) == 2, f"hidden mark: {status()['message']}")
ok(store.kv_get(conn, "douban_interests:last_full_list_at") != before, "hidden marks still count as a full list")
hidden = set()
partial.clear()

# 7 有一种第一页就连不上：这一种整个没取到，别的照存，一小时后再来
down = {("movie", "done")}
calls.clear()
r = douban_interests.run(conn)
ok(r == douban_interests.RETRY and status()["state"] == "error" and "影视「过」整个没取到" in status()["message"]
   and status()["interests"] == 3, f"whole status down: r={r} {status()['message']}")
down = set()

# 8 一条标记删了：last_seen_at 停在旧时间
marks[("book", "mark")] = []
douban_interests.run(conn)
full = int(store.kv_get(conn, "douban_interests:last_full_list_at"))
gone = conn.execute("SELECT id FROM douban_interests WHERE last_seen_at < %s", (full,)).fetchall()
ok([x["id"] for x in gone] == ["5007"], f"deleted mark left behind: {[x['id'] for x in gone]}")

conn.close()
env.finish()
