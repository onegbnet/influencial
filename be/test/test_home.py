"""测首页的现场选取（home.py、selection.py、items.py、vocab.py）：各平台条目的写法、黑白名单、地区过滤、各种选取模板（含知乎的先定池再加权，
跟前端原来 fe/src/lib/backend.ts 的 weightedPick 同一套规则），不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_home.py"""

import json, os, random, sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
json.dump(config, open(common.CONFIG_FILE, "w"))
(env.data / "secrets").mkdir()
(env.data / "secrets" / "influencial.env").write_text(env.extra_schema("PREVIEW_"))
import home, items, vocab, selection, store
items.CACHE_SECONDS = 0

conn = store.connect(init=True)
sconn = store.connect_site("preview")
T0 = 1765000000  # 2025-12-06T05:46:40Z


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Seq:
    """按给定的数依次当随机数（跟前端测试的 seq 一样）；sample 原样取前几条，测试里好算。"""
    def __init__(self, *v):
        self.v = list(v)

    def random(self):
        return self.v.pop(0)

    def randrange(self, n):
        return int(self.random() * n)

    def sample(self, xs, k):
        return list(xs)[:k]


# ---- 条目的写法 ----

def repo(i, name, pushed, commits=(), description=""):
    conn.execute(
        """INSERT INTO github_repos (id, name, description, language, homepage, topics, stars, fork, archived, size, created_at, pushed_at,
                                    raw, first_seen_at, last_seen_at, commits)
           VALUES (%s, %s, %s, '', '', '[]', %s, false, false, 1, 1700000000, %s, '{}', 1, 100, %s)""",
        (i, name, description, i, pushed, json.dumps(list(commits))))


repo(11, "myapp", T0, [{"sha": "a1", "message": "首页", "date": T0, "branch": "dev"}], "首页源码")
repo(12, "ccs", T0 + 1000000)
repo(13, "logflare", 0)
repo(14, "old", T0 - 5000000)
store.kv_set(conn, "github:last_full_list_at", "50")

conn.execute("""INSERT INTO weibo_posts (id, text, created_at, comment_count, repost_count, like_count, is_quote, raw, imported_at)
                VALUES ('w1', '<a href=x>链接</a>一句话', %s, 0, 0, 0, true, '{}', 1), ('w2', '不是语录', %s, 0, 0, 0, false, '{}', 1)""", (T0, T0))


def zhihu(token, title, created, likes=0, favorites=0, body=None, last_seen=100, ctype="answer"):
    conn.execute("""INSERT INTO zhihu_contents (id, url, content_type, title, summary, created_at, like_count, comment_count, favorite_count,
                                               first_seen_at, last_seen_at, body)
                    VALUES (%s, %s, %s, %s, '摘要[图片]', %s, %s, 0, %s, 1, %s, %s)""",
                 (f"{ctype}:{token}", f"https://zhihu/{ctype}/{token}", ctype, title, created, likes, favorites, last_seen, body))


zhihu("101", "回答一", T0, likes=10, favorites=1, body="<p>甲乙丙丁</p><p>戊己</p>")
zhihu("102", "回答二", T0 - 86400, likes=0)
zhihu("103", "删了的", T0, last_seen=1)
zhihu("201", "一篇文章", T0, ctype="article")
store.kv_set(conn, "zhihu:last_full_list_at", "50")
store.kv_set(sconn, "thoughts:zhihu", json.dumps([{"answer": "101", "text": "乙丙丁", "added_at": 1}, {"answer": "102", "text": "原文里没有"}]))

for rid, kind, title in (("r1", "book", "书评"), ("r2", "movie", "影评"), ("r3", "book", "又一篇书评")):
    conn.execute("""INSERT INTO douban_reviews (id, kind, url, title, summary, created_at, edited, useful_count, comment_count, subject_id,
                                               subject_title, raw, first_seen_at, last_seen_at)
                    VALUES (%s, %s, '', %s, '', %s, '', 3, 0, 's1', '某书', '{}', 1, 100)""", (rid, kind, title, T0))
store.kv_set(conn, "douban_reviews:last_full_list_at", "50")

conn.execute("""INSERT INTO piwigo_photos (id, title, description, media, date_taken, uploaded_at, updated_at, tags, sizes, raw, first_seen_at, last_seen_at)
                VALUES ('1234', '鸭川', '', 'photo', '2019-04-01T23:12:00Z', %s, %s, '[]', %s, '{}', 1, 100),
                       ('1235', '', '', 'video', '', %s, %s, '[]', '{}', '{}', 1, 100)""",
             (T0, T0, json.dumps({"z": {"url": "piwigo:5", "width": 640, "height": 427}}), T0, T0))
store.kv_set(conn, "piwigo:last_full_list_at", "50")

conn.execute("""INSERT INTO douban_works (id, title, year, url, position, raw, first_seen_at, last_seen_at, cover_file, cover_fetched,
                                          cover_width, cover_height, detail)
                VALUES ('b1', '示例书甲', '2013', '', 1, '{}', 1, 100, 's1.jpg', 's1.jpg', 540, 783, %s),
                       ('b2', '示例书乙', '2017', '', 2, '{}', 1, 100, NULL, NULL, NULL, NULL, NULL)""",
             (json.dumps({"subtitle": ["副标题"], "intro": "豆瓣简介"}),))
store.kv_set(conn, "douban:last_full_list_at", "50")
store.kv_set(sconn, "douban:featured", json.dumps(["b1"]))
store.kv_set(sconn, "douban:showcase", json.dumps({"b1": {"intro": "我写的说明", "link": "https://example.org/"}}))
conn.commit()

gh = {i["name"]: i for i in items.load(conn, sconn, "github.repo")}
r = gh["myapp"]
ok(r["id"] == "https://example.org/items/github.repo/11" and r["type"] == "Repository" and r["platform"] == "github.repo",
   f"repo item id/type: {r['id']} {r['type']}")
ok(r["url"] == "/to/github/repo/myapp" and r["summary"] == "首页源码" and r["updated"] == iso(T0) and r["heat"] == 11,
   f"repo item fields: {r['url']} {r.get('summary')} {r['updated']}")
ok(r["recent"] == [{"type": "Commit", "hash": "a1", "summary": "首页", "committed": iso(T0), "branch": "dev"}], f"recent commits: {r['recent']}")
ok("summary" not in gh["ccs"] and gh["logflare"]["updated"] is None, "no description -> no summary; no push time -> updated null")
ok(vocab.to_link("wechat", "article", "a=b~c") == "/to/wechat/article/a%3Db~c" and vocab.to_link("x", "中文") == "/to/x/%E4%B8%AD%E6%96%87",
   "to_link encodes like encodeURIComponent")
ok(vocab.raw_of({"id": vocab.item_id("wordpress.post", "diary/12")}) == "diary/12", "raw id round-trips through the item id")

wb = items.load(conn, sconn, "weibo.quote")
ok([(w["platform"], w["url"], w["content"]) for w in wb] == [("weibo.quote", "/to/weibo/w1", "<a href=x>链接</a>一句话")], f"weibo quotes only: {wb}")
ex = items.load(conn, sconn, "zhihu.excerpt")
ok(len(ex) == 1 and ex[0]["content"] == "乙丙丁" and ex[0]["mediaType"] == "text/plain" and ex[0]["url"] == "/to/zhihu/answer/101"
   and ex[0]["isPartOf"] == "https://example.org/items/zhihu.answer/101" and ex[0]["published"] == iso(T0),
   f"excerpts: only the verbatim one: {ex}")
za = {i["name"]: i for i in items.load(conn, sconn, "zhihu.answer")}
ok(sorted(za) == ["回答一", "回答二"] and za["回答一"]["heat"] == 30 and za["回答一"]["url"] == "/to/zhihu/answer/101"
   and za["回答一"]["summary"] == "摘要[图片]", f"answers: live answers only, heat = likes + 20 x favorites: {za.get('回答一')}")
rv = {i["name"]: i for i in items.load(conn, sconn, "douban.review")}
ok(rv["书评"]["category"] == "book" and rv["影评"]["itemReviewed"] == {"name": "某书", "category": "movie"} and rv["书评"]["url"] == "/to/douban/review/r1",
   "reviews: category is the kind, itemReviewed is the subject")
ph = {i["url"]: i for i in items.load(conn, sconn, "piwigo.photo")}
ok(ph["/photo/1234"]["image"] == {"type": "Image", "url": "/image/1234/z", "width": 640, "height": 427}
   and ph["/photo/1234"]["published"] == "2019-04-01T23:12:00Z" and ph["/photo/1234"]["category"] == "photo",
   f"photo: card image and taken time: {ph['/photo/1234']}")
ok("image" not in ph["/photo/1235"] and ph["/photo/1235"]["type"] == "Video" and ph["/photo/1235"]["published"] == iso(T0),
   "video without a card size: no image, date falls back to upload time")
wk = {i["name"]: i for i in items.load(conn, sconn, "douban.work")}
b1 = wk["示例书甲"]
ok(b1["featured"] and b1["datePublished"] == "2013" and b1["alternativeHeadline"] == "副标题" and b1["summary"] == "豆瓣简介"
   and b1["content"] == "我写的说明" and b1["image"]["url"] == "/img/douban/b1/s1.jpg"
   and b1["attachment"] == [{"type": "Link", "href": "/to/work/b1", "rel": ["alternate"]}], f"work: {b1}")
ok(not wk["示例书乙"]["featured"] and "image" not in wk["示例书乙"] and "attachment" not in wk["示例书乙"], "work without cover or showcase")
ok(items.wechat_to_id("https://mp.weixin.qq.com/s?__biz=MzA=&mid=1&idx=2&sn=" + "a" * 32) == "MzA=~1~2~" + "a" * 32
   and items.wechat_to_id("https://example.org/s?__biz=x") is None, "wechat id like the frontend's wechatToId")

# ---- 首页：各栏按配置选，兴趣栏只给勾选了的、有推送时间的 ----
out = home.home(conn, sconn, region="US")
keys = [o["key"] for o in out["outputs"]]
ok(out["@context"] == vocab.CONTEXT and keys == ["thoughts"] + ["updates"] * 5 + ["media"] * 5 + ["works", "interests"], f"outputs in order: {keys}")
by = lambda k: [o for o in out["outputs"] if o["key"] == k]  # noqa: E731
th = by("thoughts")[0]["orderedItems"]
ok(len(th) == 1 and th[0]["platform"] in ("weibo.quote", "zhihu.excerpt"), "thoughts: one from the two sources")
upd = by("updates")
ok([len(o["orderedItems"]) for o in upd] == [0, 0, 1, 0, 1], f"updates: zhihu and douban cells filled: {[len(o['orderedItems']) for o in upd]}")
ok(upd[2]["orderedItems"][0]["name"] == "回答二", "zhihu cell skips the answer already used by a thought excerpt")
ok(upd[4]["selection"]["result"]["pool"] in ("book", "movie"), "douban cell records the pool")
med = by("media")
ok([len(o["orderedItems"]) for o in med] == [0, 0, 0, 0, 2], f"media: photos fill the row: {[len(o['orderedItems']) for o in med]}")
ok(by("interests")[0]["orderedItems"] == [], "interests: nothing picked yet -> empty")
store.kv_set(sconn, "github:shown", json.dumps([11, 12, 13]))
o = home.home(conn, sconn, region="CN", only="interests")["outputs"]
ok(len(o) == 1 and [i["name"] for i in o[0]["orderedItems"]] == ["ccs", "myapp"], f"interests: picked, with a push time, newest first: {o}")
ok(o[0]["type"] == ["OrderedCollection", "Output"] and o[0]["view"] == "list" and o[0]["section"] == {"name": "兴趣"} and o[0]["totalItems"] == 2
   and o[0]["selection"]["result"] == {"pick": "all"}, "output shape")
modes = set()
for _ in range(200):
    w = home.home(conn, sconn, region="US", only="works")["outputs"][0]
    modes.add(w["selection"]["result"]["mode"])
    if w["selection"]["result"]["mode"] == "featured":
        ok_featured = [i["name"] for i in w["orderedItems"]] == ["示例书甲"]
    else:
        ok_list = [i["name"] for i in w["orderedItems"]] == ["示例书甲", "示例书乙"]
ok(modes == {"list", "featured"} and ok_featured and ok_list, f"works: both modes, featured picks among the featured: {modes}")
store.kv_set(sconn, "douban:featured", json.dumps([]))
ok(all(home.home(conn, sconn, region="US", only="works")["outputs"][0]["selection"]["result"]["mode"] == "list" for _ in range(30)),
   "works: no featured work -> only the list mode")
try:
    home.home(conn, sconn, region=None, only="nope")
    ok(False, "unknown section raises")
except home.UnknownSection:
    ok(True, "unknown section raises")

# ---- 选取：地区、黑白名单 ----
xs = [{"id": f"https://example.org/items/x/{i}", "n": i} for i in range(5)]
xs[1]["region"] = {"deny": ["CN"]}
xs[2]["region"] = {"only": ["CN"]}
ok([i["n"] for i in selection.for_region(xs, "CN")] == [0, 2, 3, 4], "mainland: deny removed, only kept")
ok([i["n"] for i in selection.for_region(xs, "US")] == [0, 1, 3, 4], "overseas: only-CN removed")
ok([i["n"] for i in selection.for_region(xs, None)] == [0, 1, 3, 4], "unknown region: treated as not in any list")
store.kv_set(sconn, "test:deny", json.dumps([3]))
ok([i["n"] for i in selection.base_list(sconn, {"deny": "test:deny"}, xs)] == [0, 1, 2, 4], "deny list")
ok(selection.base_list(sconn, {"allow": "test:none"}, xs) == [], "allow list never saved -> nothing")

# ---- 选取模板 ----
got, res = selection.run({"count": 2}, xs, random.Random(1))
ok(len(got) == 2 and len({i["n"] for i in got}) == 2 and res == {"pick": "uniform"}, f"uniform count: {[i['n'] for i in got]}")
ok(len(selection.run({}, xs)[0]) == 1 and len(selection.run({"count": 9}, xs[:2])[0]) == 2, "count defaults to 1, capped at pool size")
counts = [0] * 5
rng = random.Random(7)
for _ in range(5000):
    counts[selection.run({}, xs, rng)[0][0]["n"]] += 1
ok(all(900 < c < 1100 for c in counts), f"uniform: {counts}")
ok(len(selection.run({"fill": 5}, xs, prior=2)[0]) == 3 and selection.run({"fill": 5}, xs, prior=5)[0] == [], "fill counts what is left")
ok([i["n"] for i in selection.run({"all": True, "where": {"region.deny": ["CN"]}}, xs)[0]] == [1], "where filters by (dotted) field")

# 先定池再均等：池子机会均等，不按条数；列表字段在每个池子里各算一次
books = [{"id": f"b{i}", "category": "book"} for i in range(9)]
music = [{"id": "m1", "category": "music"}, {"id": "m2", "category": "music"}]
ok(selection.run({"pool_by": "category"}, books + music, Seq(0.0, 0.99))[0][0]["id"] == "b8"
   and selection.run({"pool_by": "category"}, books + music, Seq(0.5, 0.0)) == ([music[0]], {"pick": "uniform", "pool": "music"}),
   "pool_by: first roll picks the pool, second within it")
m = sum(selection.run({"pool_by": "category"}, books + music, rng)[0][0]["id"][0] == "m" for _ in range(20000))
ok(abs(m / 20000 - 0.5) < 0.02, f"pool_by: pools equally likely regardless of size: music {m / 200:.1f}%")
wiki = [{"id": "a", "category": ["论语", "儒家"]}, {"id": "b", "category": ["论语"]}]
pools = {}
for _ in range(3000):
    g, rs = selection.run({"pool_by": "category"}, wiki, rng)
    pools.setdefault(rs["pool"], set()).add(g[0]["id"])
ok(pools == {"论语": {"a", "b"}, "儒家": {"a"}}, f"pool_by on a list field: {pools}")
ok(selection.run({"pool_by": "context.id"}, [{"id": "p", "context": {"id": "/diary"}}], rng)[1]["pool"] == "/diary", "pool_by dotted field")
ok(selection.run({"pool_by": "category"}, [], rng) == ([], {"pick": "uniform"}), "pool_by on nothing -> nothing")

# 先定池再加权（知乎）：跟前端测试同一组数据
ZH = config["home"]["sections"][1]["cells"][2]["template"]
NOW = datetime(2026, 10, 18, 4, tzinfo=timezone.utc).timestamp()
day = lambda d: iso(NOW - d * 86400)  # noqa: E731
it = lambda i, heat, at: {"id": i, "heat": heat, "published": at}  # noqa: E731
only = lambda pool: {**ZH, "pools": [p for p in ZH["pools"] if p["name"] == pool]}  # noqa: E731
names = lambda xs: sorted(x["id"] for x in xs)  # noqa: E731

H = [it("H1", 900, "2019-03-01T00:00:00Z"), it("H2", 100, "2026-08-01T00:00:00Z"), it("H3", 300, "2026-03-01T00:00:00Z"),
     it("H4", 500, "2026-01-10T00:00:00Z"), it("H5", 50, "2025-09-01T00:00:00Z")]
ok(selection.half_year_window(datetime(2026, 1, 15, tzinfo=timezone.utc).timestamp()) == ("2025-07-01", "2026-01-01")
   and selection.half_year_window(datetime(2026, 3, 31, 16, tzinfo=timezone.utc).timestamp()) == ("2026-01-01", "2026-07-01")
   and selection.half_year_window(datetime(2026, 9, 30, 16, tzinfo=timezone.utc).timestamp()) == ("2026-07-01", "2027-01-01"),
   "half-year window by Beijing date")
ok(selection.shift_half_years("2026-07-01", -1) == "2026-01-01" and selection.shift_half_years("2026-01-01", -1) == "2025-07-01"
   and selection.shift_half_years("2025-07-01", 1) == "2026-01-01", "shift half-years")
near = lambda a, b: all(abs(x - y) < 1e-9 for x, y in zip(a, b)) and len(a) == len(b)  # noqa: E731
ok(near(selection.quantile_weights([1, 1000], (0.1, 0.9)), [0.25, 0.75]) and near(selection.quantile_weights([0, 5, 0, 7], (0.1, 0.9)), [0, 0.25, 0, 0.75])
   and near(selection.quantile_weights([3, 3, 3], (0.1, 0.9)), [0.5] * 3), "quantile weights: rank only, zeros out, ties share")
_, heads = selection._plan(ZH["pools"][1], ZH["expand"]["hot"], H, Seq(), NOW)
ok(names(heads(0)) == ["H2"] and names(heads(1)) == ["H2", "H3", "H4"] and names(heads(2)) == ["H2", "H3", "H4", "H5"]
   and heads(15) is not None and heads(16) is None, "hot: each round extends the window back half a year, stops at the oldest")
ok(selection.run(only("hot"), H, Seq(0.0, 0.7, 0.0), now=NOW) == ([H[0]], {"pool": "hot", "coin": "tails"}), "hot + tails: uniform over the hot pool")
X = [it("X", 80, "2026-09-01T00:00:00Z")]
ok(selection.run(only("hot"), X, Seq(0.0, 0.2, 0.5), now=NOW)[0] == X, "hot: only one item at all -> expansion ends, pick it")
Lw = [it("L1", 0, day(3)), it("L2", 5, day(10)), it("L3", 0, day(20)), it("L4", 7, day(45)), it("L5", 9, day(200)), it("L6", 9, day(400))]
base, heads = selection._plan(ZH["pools"][0], ZH["expand"]["latest"], Lw, Seq(), NOW)
ok(names(base) == ["L1", "L2", "L3"] and names(heads(1)) == ["L1", "L2", "L3", "L4"] and heads(6) is not None and heads(7) is None,
   "latest: base is 30 days, round 1 is 60 days, stops once it covers the oldest within 365 days")
ok(selection.run(only("latest"), Lw, Seq(0.0, 0.2, 0.2), now=NOW)[0][0]["id"] == "L2"
   and selection.run(only("latest"), Lw, Seq(0.0, 0.2, 0.3), now=NOW)[0][0]["id"] == "L4",
   "latest + heads: one item with heat -> expand to 60 days, quantile weights 0.25 : 0.75")
ok(selection.run(only("latest"), Lw, Seq(0.0, 0.7, 0.99), now=NOW)[0][0]["id"] == "L3", "latest + tails: uniform over the 30-day pool only")
flat = [it("Z1", 0, day(1)), it("Z2", 0, day(2))]
ok(selection.run(only("latest"), flat, Seq(0.0, 0.2, 0.99), now=NOW)[0][0]["id"] == "Z2", "nothing with heat -> uniform over the base pool")
sample = [it(f"R{i}", 10 if i in (5, 40) else 0, day(i)) for i in range(120)]
base, heads = selection._plan(ZH["pools"][2], ZH["expand"]["random"], sample, Seq(), NOW)
ok(len(base) == 30 and len(heads(1)) == 60 and len(heads(2)) == 90 and heads(3) is None, "random: rounds use 30/60/90 of the sample")
ok(selection.run(only("random"), sample, Seq(0.0, 0.2, 0.2), now=NOW)[0][0]["id"] == "R5"
   and selection.run(only("random"), sample, Seq(0.0, 0.2, 0.8), now=NOW)[0][0]["id"] == "R40", "random + heads: expand to 60 when only one has heat")
ok(selection.run(ZH, [], rng, now=NOW) == ([], {}), "all pools empty -> nothing")

# 概率：三个池子各约 1/3；最火池里每条 = 1/2 x 扩一轮后的分位权重占比 + 1/2 x 1/5
cnt, hot_per = {}, {}
pool_all = Lw + H + sample
for _ in range(60000):
    g, rs = selection.run(ZH, pool_all, rng, now=NOW)
    cnt[rs["pool"]] = cnt.get(rs["pool"], 0) + 1
    if rs["pool"] == "hot":
        hot_per[g[0]["id"]] = hot_per.get(g[0]["id"], 0) + 1
ok(all(abs(cnt[k] / 60000 - 1 / 3) < 0.02 for k in ("latest", "hot", "random")), f"die ~1/3 each: {cnt}")
# 最火池（前 100 名里有热度的）：H1–H5、L2、L4、L5、L6、R5、R40；当前窗口 2026-07～12 里有 H2、L2、L4（9 月以后）……按实际算期望
hot_pool = [x for x in pool_all if x["heat"] > 0]
win = [x for x in hot_pool if "2026-07-01" <= selection.beijing_date(selection._ts(x)) < "2027-01-01"]
w = selection.quantile_weights([x["heat"] for x in win], (0.1, 0.9))
expect = {x["id"]: 0.5 / len(hot_pool) for x in hot_pool}
for x, wt in zip(win, w):
    expect[x["id"]] += 0.5 * wt / sum(w)
ok(all(abs(hot_per.get(k, 0) / cnt["hot"] - e) < 0.02 for k, e in expect.items()),
   "hot shares: " + " ".join(f"{k} {hot_per.get(k, 0) / cnt['hot']:.3f}/{e:.3f}" for k, e in expect.items()))

# 模式
mx = [{"id": "a", "featured": True}, {"id": "b", "featured": False}]
MODES = {"modes": [{"name": "list", "all": True}, {"name": "featured", "where": {"featured": True}, "count": 1}]}
ok(selection.run(MODES, mx, Seq(0.0)) == (mx, {"mode": "list", "pick": "all"})
   and selection.run(MODES, mx, Seq(0.9, 0.0)) == ([mx[0]], {"mode": "featured", "pick": "uniform"}), "modes: pick a mode, then run it")
ok(selection.run(MODES, [mx[1]], Seq(0.9)) == ([mx[1]], {"mode": "list", "pick": "all"}), "modes: a mode with nothing to pick is skipped")

for bad in ({"pools_": []}, {"sort": [{"by": "x"}]}, {"all": True, "sort": [{"by": "x", "order": "up"}]}, {"count": 0}, {"fill": 5, "count": 1},
            {"pool_by": "category", "count": 2}, {"modes": [{"all": True}]}, {**ZH, "pick_pool": "weighted"},
            {**ZH, "coin": {"tails": "uniform", "heads": {"factors": [{"time": {}}]}}}, {"pools": [{"name": "x", "kind": "nope"}], "coin": ZH["coin"]}):
    try:
        selection.run(bad, xs, now=NOW)
        ok(False, f"bad template {bad} raises")
    except selection.BadTemplate:
        ok(True, f"bad template {str(bad)[:60]} raises")

# 跟站点无关的平台：过期了先给旧的、后台换新；换好了就是新的
import time
items.CACHE_SECONDS = 0.2
first = items.load(conn, sconn, "weibo.quote")
conn.execute("UPDATE weibo_posts SET text = '换了一句' WHERE id = 'w1'")
conn.commit()
ok(items.load(conn, sconn, "weibo.quote") is first, "cache: within the time, the same list")
time.sleep(0.3)
ok(items.load(conn, sconn, "weibo.quote") is first, "cache: expired -> still the old list right away, refreshed in the background")
for _ in range(50):
    if items.load(conn, sconn, "weibo.quote")[0]["content"] == "换了一句":
        break
    time.sleep(0.1)
ok(items.load(conn, sconn, "weibo.quote")[0]["content"] == "换了一句", "cache: the background refresh lands")
ok(items.load(conn, sconn, "zhihu.excerpt") is not items.load(conn, sconn, "zhihu.excerpt"), "cache: site-dependent sources are never cached")
items.CACHE_SECONDS = 0

sconn.close()
conn.close()
env.finish()
