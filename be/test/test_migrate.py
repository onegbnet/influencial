"""测 SQLite → PG 的一次性迁移：数据和计数原样搬过去、逐行核对、只搬一次。

用法：python3 be/test/test_migrate.py（数据库用 PG 测试库）
"""

import os, sqlite3, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import Env

env = Env()
ok = env.ok

# 造一个 SQLite 时期的库，表结构照旧版
src = sqlite3.connect(env.data / "ognb.db")
src.executescript("""
CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE zhihu_contents (url TEXT PRIMARY KEY, content_type TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL,
  created_at INTEGER NOT NULL, like_count INTEGER NOT NULL, comment_count INTEGER NOT NULL, favorite_count INTEGER NOT NULL,
  first_seen_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL, body TEXT, body_fetched_at INTEGER, body_error TEXT);
""")
for i in range(300):
    src.execute("INSERT INTO zhihu_contents VALUES (?, 'answer', ?, '摘要', ?, ?, 1, 2, 10, 20, ?, ?, ?)",
                (f"https://www.zhihu.com/answer/{i}", f"标题'{i}\"", 1700000000 + i, i,
                 f"<p>全文 {i}</p>" if i < 200 else None, 1800000000 if i < 200 else None,
                 "Code=10001 内容不可用" if i == 250 else None))
src.executemany("INSERT INTO kv VALUES (?, ?)", [("zhihu:body_day", "2026-10-18"), ("zhihu:body_used", "100"),
                ("zhihu:last_full_list_at", "20"), ("last_run:zhihu", "123"), ("next_run:zhihu", "999"),
                ("next_run:snapshot", "999")])
src.commit()
src.close()

import migrate, store
conn = store.connect(init=True)
migrate.run(conn)
rows = conn.execute("SELECT * FROM zhihu_contents ORDER BY created_at").fetchall()
ok(len(rows) == 300 and sum(r["body"] is not None for r in rows) == 200, f"rows={len(rows)}")
ok(rows[5]["id"] == "answer:5" and rows[5]["title"] == "标题'5\"" and rows[5]["body"] == "<p>全文 5</p>", "row content")
ok(rows[250]["body_error"] == "Code=10001 内容不可用", "body_error kept")
kv = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM kv").fetchall()}
ok(kv.get("zhihu:body_used") == "100" and kv.get("last_run:zhihu") == "123" and kv.get("zhihu:last_full_list_at") == "20",
   "quota and schedule carried over")
ok("next_run:zhihu" not in kv and "next_run:snapshot" not in kv, "stale keys not carried")
ok(kv.get("migrated_from_sqlite", "").count("rows=300 bodies=200") == 1, f"done marker: {kv.get('migrated_from_sqlite')}")

# 再跑一次是空操作：PG 里后来的改动不会被旧数据盖掉
conn.execute("UPDATE zhihu_contents SET like_count = 9999 WHERE id = 'answer:1'")
conn.commit()
migrate.run(conn)
ok(conn.execute("SELECT like_count FROM zhihu_contents WHERE id = 'answer:1'").fetchone()["like_count"] == 9999,
   "second run is a no-op")
ok((env.data / "ognb.db").exists(), "SQLite file left in place")

conn.close()
env.finish()
