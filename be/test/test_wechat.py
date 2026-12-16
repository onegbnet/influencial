"""用假的微信公众号接口测 wechat.run：换令牌、翻页取已发布的文章（一次发布里多篇）、各种错误码分类、没了的文章，不联网（数据库用 PG 测试库）。
用法：python3 be/test/test_wechat.py"""

import json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
json.dump(json.load(open(APP / "config.example.json")), open(common.CONFIG_FILE, "w"))
import api, creds, store, wechat
wechat.PAUSE = 0
wechat.PER_PAGE = 2

conn = store.connect(init=True)
os.makedirs(env.data / "secrets", exist_ok=True)
(env.data / "secrets" / "influencial.env").write_text("")
def status(): return store.job_statuses(conn)["wechat"]

PUBS = [
    {"article_id": "A1", "update_time": 1700000100, "content": {"create_time": 1700000000, "update_time": 1700000100, "news_item": [
        {"title": "头条", "author": "站长", "digest": "摘要一", "content": "<p>正文一</p>", "content_source_url": "", "thumb_url": "https://mmbiz.qpic.cn/a/0",
         "url": "http://mp.weixin.qq.com/s?__biz=x&mid=1&idx=1&sn=a", "is_deleted": False},
        {"title": "次条", "author": "", "digest": "", "content": "<p>正文二</p>", "content_source_url": "https://example.com", "thumb_url": "",
         "url": "http://mp.weixin.qq.com/s?__biz=x&mid=1&idx=2&sn=b", "is_deleted": False}]}},
    {"article_id": "A2", "update_time": 1700000300, "content": {"create_time": 1700000200, "update_time": 1700000300, "news_item": [
        {"title": "第二次发布", "author": "站长", "digest": "摘要三", "content": "<p>正文三</p>", "content_source_url": "", "thumb_url": "",
         "url": "http://mp.weixin.qq.com/s?__biz=x&mid=2&idx=1&sn=c", "is_deleted": False}]}},
    {"article_id": "A3", "update_time": 1700000500, "content": {"create_time": 1700000400, "update_time": 1700000500, "news_item": [
        {"title": "已删除的", "author": "", "digest": "", "content": "", "content_source_url": "", "thumb_url": "", "url": "", "is_deleted": True}]}},
]
# 素材库里的图文：M1 的第一篇跟已发布的 A1 头条是同一篇（地址一样，只留已发布的那份），M2 没有 create_time。
MATERIALS = [
    {"media_id": "M1", "update_time": 1600000100, "content": {"create_time": 1600000000, "update_time": 1600000100, "news_item": [
        {"title": "头条（同一篇）", "author": "站长", "digest": "", "content": "<p>重复</p>", "content_source_url": "", "thumb_url": "",
         "url": "https://mp.weixin.qq.com/s?__biz=x&mid=1&idx=1&sn=a#rd", "is_deleted": False},
        {"title": "素材里的次条", "author": "", "digest": "d", "content": "<p>素材正文</p>", "content_source_url": "", "thumb_url": "https://mmbiz.qpic.cn/m/0",
         "url": "http://mp.weixin.qq.com/s?__biz=x&mid=9&idx=2&sn=z"}]}},
    {"media_id": "M2", "update_time": 1500000000, "content": {"news_item": [
        {"title": "只在素材里", "author": "", "digest": "", "content": "<p>老文章</p>", "content_source_url": "", "thumb_url": "",
         "url": "http://mp.weixin.qq.com/s?__biz=x&mid=8&idx=1&sn=y"}]}},
]
calls, fail = [], {}


def fake_call(path, body=None, **query):
    calls.append((path, body, query))
    if "err" in fail:
        raise fail["err"]
    if path == "stable_token":
        assert body["appid"] == "wxappid0000000001" and body["secret"] == "s3cret" and body["grant_type"] == "client_credential", body
        return {"access_token": "AT", "expires_in": 7200}
    if path == "freepublish/batchget":
        assert query == {"access_token": "AT"}, query
        o, n = body["offset"], body["count"]
        return {"total_count": len(PUBS), "item_count": len(PUBS[o:o + n]), "item": PUBS[o:o + n]}
    if path == "material/batchget_material":
        assert body["type"] == "news" and query == {"access_token": "AT"}, (body, query)
        o, n = body["offset"], body["count"]
        return {"total_count": len(MATERIALS), "item_count": len(MATERIALS[o:o + n]), "item": MATERIALS[o:o + n]}
    raise AssertionError(path)


real_call = wechat.call
wechat.call = fake_call

# 没凭据：不调接口
ok(wechat.run(conn) == wechat.RETRY and status()["state"] == "no_secret" and not calls, "no creds -> no_secret, no call")
creds.set_value("wechat-appid", "wxappid0000000001")
ok(wechat.run(conn) == wechat.RETRY and status()["state"] == "no_secret" and not calls, "only the AppID -> still no_secret")
ok(creds.set_value("wechat-secret", "s3cret") == ("wechat",), "pasting the secret wakes the job")
ok("s3cret" not in json.dumps(creds.info()) and set(creds.info()) >= {"wechat-appid", "wechat-secret"}, "info() has the two entries, never the values")

# 正常：翻页，一次发布里的多篇各存一行
r = wechat.run(conn)
rows = {x["title"]: x for x in conn.execute("SELECT * FROM wechat_articles").fetchall()}
ok(r is None and status()["state"] == "ok" and status()["articles"] == 6
   and set(rows) == {"头条", "次条", "第二次发布", "已删除的", "素材里的次条", "只在素材里"}, f"published + material articles, the duplicate dropped: {status()['message']}")
ok("已发布 4" in status()["message"] and "素材库图文 2" in status()["message"], "message counts both sources")
ok([c[1]["offset"] for c in calls if c[0] == "freepublish/batchget"] == [0, 2] and [c[1]["offset"] for c in calls if c[0] == "material/batchget_material"] == [0],
   "both lists paged by offset until total_count")
ok(rows["头条"]["source"] == "publish" and rows["只在素材里"]["source"] == "material" and rows["只在素材里"]["created_at"] == 1500000000
   and rows["素材里的次条"]["created_at"] == 1600000000, "source column; material without create_time uses update_time")
ok(rows["头条"]["content"] == "<p>正文一</p>" and rows["头条"]["thumb_url"].endswith("/a/0") and rows["头条"]["created_at"] == 1700000000
   and rows["次条"]["idx"] == 1 and rows["次条"]["article_id"] == "A1" and rows["已删除的"]["is_deleted"] is True, "fields, idx, created_at, is_deleted")
ok(len({x["id"] for x in rows.values()}) == 6 and all(len(x["id"]) == 12 for x in rows.values()) and "content" not in rows["头条"]["raw"], "12-char ids, raw has no content")
ok("AT" not in json.dumps(status()), "no token in the status")

# 再跑一轮：不增行，改了的更新
PUBS[0]["content"]["news_item"][0]["title"] = "头条（改）"
wechat.run(conn)
ok(conn.execute("SELECT COUNT(*) AS n FROM wechat_articles").fetchone()["n"] == 6
   and conn.execute("SELECT title FROM wechat_articles WHERE article_id = 'A1' AND idx = 0").fetchone()["title"] == "头条（改）", "second run updates in place")

# 错误分类
fail["err"] = wechat.AuthError("出口 IP 不在公众号的 IP 白名单里（假的）")
ok(wechat.run(conn) == wechat.RETRY and status()["state"] == "auth_invalid" and "白名单" in status()["message"], "whitelist -> auth_invalid")
fail["err"] = wechat.FetchError("连不上（假的）")
ok(wechat.run(conn) == wechat.RETRY and status()["state"] == "error", "network -> error")
fail.clear()


# 真的 call（接口回 errcode 时怎么分类）：用假的 HTTP 回复测
import urllib.request
real_urlopen = urllib.request.urlopen


class FakeResp:
    def __init__(self, body): self.body = body
    def read(self, n=-1): return self.body
    def __enter__(self): return self
    def __exit__(self, *a): return False


def classify(reply):
    urllib.request.urlopen = lambda req, timeout=0: FakeResp(json.dumps(reply).encode())
    try:
        real_call("x", {}, access_token="SECRETTOKEN")
    except wechat.AuthError as e:
        return "auth", str(e)
    except wechat.FetchError as e:
        return "fetch", str(e)
    return "ok", ""


for code, kind, word in [(40164, "auth", "IP 白名单"), (61004, "auth", "IP 白名单"), (40125, "auth", "AppSecret"), (40013, "auth", "AppSecret"),
                         (48001, "auth", "权限"), (45009, "fetch", "45009"), (-1, "fetch", "-1")]:
    k, msg = classify({"errcode": code, "errmsg": "invalid ip 1.2.3.4"})
    ok(k == kind and word in msg and "SECRETTOKEN" not in msg, f"errcode {code} -> {kind}")
ok(classify({"errcode": 0, "errmsg": "ok", "x": 1})[0] == "ok" and classify({"x": 1})[0] == "ok", "errcode 0 / none is fine")
import http.client
tries = []
def cut(req, timeout=0):
    tries.append(1)
    raise http.client.IncompleteRead(b"abc", 5)
urllib.request.urlopen = cut
wechat.PAUSE = 0
try:
    real_call("x")
    ok(False, "IncompleteRead should raise")
except wechat.FetchError as e:
    ok(len(tries) == wechat.TRIES and "回复不完整" in str(e), "truncated reply: retried once, then FetchError")
urllib.request.urlopen = lambda req, timeout=0: FakeResp(b"<html>")
try:
    real_call("x")
    ok(False, "non-JSON should raise")
except wechat.FetchError as e:
    ok("不是 JSON" in str(e), "non-JSON -> FetchError")

# 没了的文章：下一轮列表里没有，/v1/status 不再算它
PUBS.pop(1)
import time
conn.execute("UPDATE wechat_articles SET last_seen_at = last_seen_at - 5")
conn.commit()
urllib.request.urlopen = real_urlopen
wechat.run(conn)
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + env.extra_schema("PROD_") + env.source_readonly())
import urllib.error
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


# 勾选（所有者定的：只从勾选的里挑选、显示）：没勾过一篇都不给；后台列全部、可以勾选，存在这个站点的库。
# 首页那一格的条目（items.py 的 wechat.article）就是从 api.wechat_articles 这份勾选了的列表来的。
sconn = store.connect_site("prod")
def pub():
    return api.wechat_articles(conn, sconn)["items"]
ok(pub() == [], "nothing shown until the owner ticks some")
s_, adm = req("/v1/admin/wechat", "adm")
titles = {i["title"]: i["id"] for i in adm["items"]}
ok(s_ == 200 and sorted(titles) == sorted(["头条（改）", "次条", "素材里的次条", "只在素材里"]) and not any(i["shown"] for i in adm["items"])
   and all(set(i) == {"id", "title", "author", "digest", "url", "created_at", "published_on", "source", "shown"} and "content" not in i and i["published_on"] is None
           for i in adm["items"])
   and [i["created_at"] for i in adm["items"]] == sorted((i["created_at"] for i in adm["items"]), reverse=True), "admin list: everything current, none ticked, no content, newest first")
ok(req("/v1/admin/wechat", "tok")[0] in (401, 403), "the read token can't read the admin list")
ok(req("/v1/admin/wechat", "adm", {"ids": [titles["次条"], "nothere"]})[1]["error"] == "unknown_article"
   and req("/v1/admin/wechat", "adm", {"ids": [1]})[1]["error"] == "bad_ids" and req("/v1/admin/wechat", "adm", {"nope": 1})[1]["error"] == "bad_ids", "unknown or badly shaped ids are refused as a whole")
ok(pub() == [], "a refused save changes nothing")
s_, saved = req("/v1/admin/wechat", "adm", {"ids": [titles["只在素材里"], titles["头条（改）"], titles["头条（改）"]]})
ok(s_ == 200 and saved["ids"] == sorted({titles["只在素材里"], titles["头条（改）"]}) and saved["dates"] == {}, "saved, duplicates folded, no dates is fine")
shown_ = pub()
ok(sorted(i["title"] for i in shown_) == ["只在素材里", "头条（改）"] and all(i["url"].startswith("http") and "content" not in i for i in shown_)
   and [i["created_at"] for i in shown_] == sorted((i["created_at"] for i in shown_), reverse=True), "public list: only the ticked, newest first, no content")
ok(req("/v1/admin/wechat", "adm")[1]["items"][0]["shown"] in (True, False) and sum(i["shown"] for i in req("/v1/admin/wechat", "adm")[1]["items"]) == 2, "admin list marks the ticked ones")
ok(req("/v1/status")[1]["wechat"] == {"articles": 4, "shown": 2}, "status: articles and ticked count")
# 发布日（接口只给最后修改时间，真实发布日由所有者填）：校验、保存、公开列表和后台列表里带上；没填的是 null；填了空串的不存
bad = lambda dates: req("/v1/admin/wechat", "adm", {"ids": [], "dates": dates})
ok(bad({titles["头条（改）"]: "2020-02-30"})[1]["error"] == "bad_date" and bad({titles["头条（改）"]: "2020-2-3"})[1]["error"] == "bad_date"
   and bad({titles["头条（改）"]: 20200203})[1]["error"] == "bad_dates" and bad({"nothere": "2020-01-01"})[1]["error"] == "unknown_article"
   and bad([])[1]["error"] == "bad_dates", "bad dates refused as a whole: not a real day, wrong shape, unknown article")
ok(len(pub()) == 2, "a refused save changed nothing")
a_, b_ = titles["头条（改）"], titles["只在素材里"]
s_, saved = req("/v1/admin/wechat", "adm", {"ids": [a_, b_], "dates": {a_: "2020-04-26", titles["次条"]: "2019-12-31", b_: ""}})
ok(s_ == 200 and saved["dates"] == {a_: "2020-04-26", titles["次条"]: "2019-12-31"}, f"dates saved (also for an article that isn't ticked), empty ones dropped: {saved['dates']}")
shown_ = {i["title"]: i for i in pub()}
ok(shown_["头条（改）"]["published_on"] == "2020-04-26" and shown_["只在素材里"]["published_on"] is None and shown_["头条（改）"]["created_at"], "public list: published_on where filled, null otherwise, created_at still there")
adm2 = {i["title"]: i for i in req("/v1/admin/wechat", "adm")[1]["items"]}
ok(adm2["次条"]["published_on"] == "2019-12-31" and adm2["次条"]["shown"] is False, "admin list shows dates of un-ticked articles too")
req("/v1/admin/wechat", "adm", {"ids": [a_, b_]})
ok(all(i["published_on"] is None for i in req("/v1/admin/wechat", "adm")[1]["items"]), "a save without dates clears them (the whole page is replaced)")
req("/v1/admin/wechat", "adm", {"ids": [a_, b_], "dates": {a_: "2020-04-26"}})

# 勾选的文章后来没了（列表里不再有）：公开列表不给、状态不算
conn.execute("UPDATE wechat_articles SET last_seen_at = last_seen_at - 1000000 WHERE title = %s", ("只在素材里",))
conn.commit()
ok([i["title"] for i in pub()] == ["头条（改）"] and req("/v1/status")[1]["wechat"] == {"articles": 3, "shown": 1}, "a ticked article that is gone drops out")

# 首页条目：原文地址认得出跳转页的号才给（测试数据里的 sn 不是 32 位，都认不出）
import items
items.CACHE_SECONDS = 0
ok(items.load(conn, sconn, "wechat.article") == [], "homepage items: articles whose link can't become a jump-page id are left out")
sn = "a" * 32
conn.execute("UPDATE wechat_articles SET url = %s WHERE title = %s", (f"http://mp.weixin.qq.com/s?__biz=x&mid=1&idx=1&sn={sn}", "头条（改）"))
conn.commit()
w = items.load(conn, sconn, "wechat.article")
ok([(i["name"], i["url"], i["published"]) for i in w] == [("头条（改）", f"/to/wechat/article/x~1~1~{sn}", "2020-04-26")],
   f"homepage item: jump-page link, the owner-filled date: {w}")
sconn.close()

srv.shutdown()
conn.close()
env.finish()
