"""测主进程的调度：按上次跑的时间加 config.json 里现在的间隔算；重试时间优先；设置文件改坏了沿用旧的。

用法：python3 be/test/test_schedule.py（数据库用 PG 测试库）
"""

import json, os, sys, types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import Env

env = Env()
import common
common.CONFIG_FILE = env.data / "config.json"
import main, store
ok = env.ok

def set_every(sec):
    json.dump({"fake": {"every_seconds": sec}}, open(common.CONFIG_FILE, "w"))

results = []
job = types.SimpleNamespace(every=lambda: common.cfg("fake", "every_seconds"), run=lambda conn: results.pop(0))
conn = store.connect(init=True)
t = [1_000_000]
main.now = lambda: t[0]

set_every(3600)
ok(main.is_due(conn, "fake", job), "never run -> due")
results.append(None); main.run_job(conn, "fake", job)
ok(not main.is_due(conn, "fake", job), "just ran -> not due")
t[0] += 1800
ok(not main.is_due(conn, "fake", job), "half interval -> not due")
set_every(900)
ok(main.is_due(conn, "fake", job), "interval shortened in config -> due at once")

results.append(600); main.run_job(conn, "fake", job)
ok(not main.is_due(conn, "fake", job), "retry set -> not due before retry")
t[0] += 600
ok(main.is_due(conn, "fake", job), "retry time reached -> due")
results.append(None); main.run_job(conn, "fake", job)
ok(store.kv_get(conn, "retry_at:fake") is None, "success clears retry")

common.CONFIG_FILE.write_text("{ broken")
ok(job.every() == 900, "broken config -> keep last good value")

# 设置里少了任务的键：tick 不抛错，这个任务记 error；键补回来就恢复
import json as _json
main.JOBS = {"fake": job}
_json.dump({"other": {}}, open(common.CONFIG_FILE, "w"))
results.clear()
try:
    main.tick(conn); raised = False
except Exception:
    raised = True
st = store.job_statuses(conn).get("fake", {})
ok(not raised and st.get("state") == "error" and "KeyError" in st.get("message", ""), f"missing config key isolated: {st}")
set_every(1)
t[0] += 10
results.append(None); main.tick(conn)
ok(results == [] and store.kv_get(conn, "last_run:fake") == str(t[0]), "job runs again once key is back")

# "off": true 的任务不跑、状态记 off；去掉就接着跑
def set_off(off):
    _json.dump({"fake": {"every_seconds": 1, "off": off}}, open(common.CONFIG_FILE, "w"))

set_off(True)
t[0] += 10
results[:] = [None]; main.tick(conn); main.tick(conn)
ok(results == [None] and store.job_statuses(conn)["fake"]["state"] == "off", "off job is not run, status says off")
set_off(False)
main.tick(conn)
ok(results == [], "switched back on -> runs")

conn.close()
env.finish()
