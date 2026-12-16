"""用假的 zhihu-cli 测 zhihu.run 的几种情况，不联网（数据库用 PG 测试库）。用法：python3 be/test/test_zhihu.py"""

import json, os, shutil, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, HERE, Env

env = Env()
D = str(env.data)
os.makedirs(D + "/bin")
shutil.copy(HERE / "fake-zhihu-cli", D + "/bin/zhihu-cli")
import common
# 测试用自己的设置文件，不碰 app/config.json
common.CONFIG_FILE = env.data / "config.json"
def set_cfg(**zhihu_kv):
    c = json.load(open(APP / "config.example.json"))
    c["zhihu"].update(zhihu_kv)
    json.dump(c, open(common.CONFIG_FILE, "w"))
set_cfg(body_daily=30)
import store, zhihu
zhihu.PAUSE = 0
types = ["answer", "article", "pin", "zvideo", "question"]
items = [{"ContentType": types[i % 5], "Url": f"https://www.zhihu.com/x/{i}", "CreatedAt": 1700000000 + i,
          "LikeCount": i, "CommentCount": 0, "FavoriteCount": 0, "Title": f"t{i}", "Summary": "s"} for i in range(120)]
fx = {"items": items, "unavailable": ["https://www.zhihu.com/x/118"]}
def save(): json.dump(fx, open(D + "/fixture.json", "w"))
def status(): return store.job_statuses(conn)["zhihu"]
def calls(): return open(D + "/calls.log").read().splitlines() if os.path.exists(D + "/calls.log") else []
save()
conn = store.connect(init=True)
def q1(sql, *params): return next(iter(conn.execute(sql, params).fetchone().values()))
ok = env.ok

# 1 没凭证
r = zhihu.run(conn); ok(r == 600 and status()["state"] == "no_secret", f"no secret -> {r} {status()['state']}")
ok(not any(c.startswith("me ") for c in calls()), "no secret: no API calls")

# 2 正常
os.makedirs(D + "/secrets"); open(D + "/secrets/influencial.env", "w").write("ZHIHU_ACCESS_SECRET='good'\n")
r = zhihu.run(conn); st = status()
n = q1("SELECT COUNT(*) FROM zhihu_contents")
b = q1("SELECT COUNT(*) FROM zhihu_contents WHERE body IS NOT NULL")
e = conn.execute("SELECT id, body_error FROM zhihu_contents WHERE body_error IS NOT NULL").fetchall()
pages = sum(1 for c in calls() if c.startswith("me contents"))
ok(r is None and st["state"] == "ok" and n == 120 and pages == 3, f"list: state={st['state']} n={n} pages={pages}")
ok(b == 29 and len(e) == 1 and e[0]["id"] == "zvideo:118", f"bodies: got={b} errors={e} msg={st['message']}")
ok(q1("SELECT COUNT(*) FROM zhihu_contents WHERE body IS NOT NULL AND content_type='question'") == 0, "no question bodies")
ok(store.kv_get(conn, "zhihu:body_used") == "30", f"body_used={store.kv_get(conn, 'zhihu:body_used')}")
ok(q1("SELECT id FROM zhihu_contents WHERE url = %s", "https://www.zhihu.com/x/7") == "pin:7", "id is <type>:<last url segment>")

# 3 同一天再跑：额度已满，不再取全文
before = len(calls()); r = zhihu.run(conn)
ok(not any(c.startswith("me content ") for c in calls()[before:]), "daily cap respected on second run")

# 3b 同一天调高上限：不重启，下一轮就按新上限多取
set_cfg(body_daily=33)
zhihu.run(conn)
b3 = q1("SELECT COUNT(*) FROM zhihu_contents WHERE body IS NOT NULL")
ok(b3 == 29 + 3 and store.kv_get(conn, "zhihu:body_used") == "33", f"raised cap applies without restart: bodies={b3}")
set_cfg(body_daily=30)

# 4 换一天：继续取，中途额度用完（exit 4）
store.kv_set(conn, "zhihu:body_day", "2000-01-01")
fx["body_quota_after"] = 33 + 5; save()
r = zhihu.run(conn); st = status()
b2 = q1("SELECT COUNT(*) FROM zhihu_contents WHERE body IS NOT NULL")
ok(st["state"] == "ok" and "额度用完" in st["message"] and b2 == 32 + 5 and "本轮取全文 5 篇" in st["message"]
   and store.kv_get(conn, "zhihu:body_used") == "30", f"body quota: bodies={b2} msg={st['message']}")
fx.pop("body_quota_after"); save()

# 5 条目被删：下一轮完整列表后 last_seen_at 落后
fx["items"] = items[:100]; save(); time.sleep(1.1)
r = zhihu.run(conn)
last = int(store.kv_get(conn, "zhihu:last_full_list_at"))
gone = q1("SELECT COUNT(*) FROM zhihu_contents WHERE last_seen_at < %s", last)
ok(gone == 20, f"deleted items detected: {gone}")

# 5b 链接换了写法（同一条回答），按 id 认作同一条，不会撞主键
fx["items"][0] = dict(items[0], Url="https://www.zhihu.com/question/9/x/0"); save()
r = zhihu.run(conn)
ok(status()["state"] == "ok" and q1("SELECT url FROM zhihu_contents WHERE id = 'answer:0'").endswith("/question/9/x/0"),
   f"url form change keeps id: {status()['message']}")

# 6 列表限流
fx["list_quota"] = True; save()
r = zhihu.run(conn); ok(status()["state"] == "quota" and r is None, f"list quota -> {status()['state']} {r}")
fx.pop("list_quota"); save()

# 7 凭证失效：标 auth_invalid，凭证不换就不再调接口；换了就恢复
open(D + "/secrets/influencial.env", "w").write("ZHIHU_ACCESS_SECRET=bad\n")
r = zhihu.run(conn); ok(status()["state"] == "auth_invalid" and r == 600, f"bad secret -> {status()['state']}")
before = len(calls()); zhihu.run(conn)
ok(not any(c.startswith("me ") for c in calls()[before:]), "bad secret unchanged: no API calls")
open(D + "/secrets/influencial.env", "w").write("ZHIHU_ACCESS_SECRET=good2\n")
r = zhihu.run(conn); ok(status()["state"] == "ok", f"new secret -> {status()['state']}")
st = store.job_statuses(conn)
ok("good" not in json.dumps(st) and "bad" not in json.dumps(st).replace("bad_", ""), "job status has no secret values")

conn.close()
env.finish()
