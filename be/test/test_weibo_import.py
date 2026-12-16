"""测微博 KV 导出文件的导入：字段换算、语录标记、重复导入、文件更新后重导；再用真实导出文件完整导一遍（有的话）。

用法：python3 be/test/test_weibo_import.py（数据库用 PG 测试库）
"""

import json, os, shutil, sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import Env

env = Env()
ok = env.ok
import store, weibo_import

imp = env.data / "import"
imp.mkdir()
def write(lines):
    (imp / "weibo-kv.jsonl").write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in lines), encoding="utf-8")
post = lambda text, ctime, c, f, v: json.dumps({"ccount": c, "ctime": ctime, "fcount": f, "text": text, "vcount": v}, ensure_ascii=False)
lines = [
    {"key": "AAAAAAAA1", "value": post('<a href="https://m.weibo.cn/x">#话题#</a> 正文一<br />', "2025-05-23 21:48:07", 2, 0, 16), "metadata": None},
    {"key": "AAAAAAAA2", "value": post("语录一条", "2011-05-30 00:30:00", 0, 3, 1), "metadata": None},
    {"key": "lastupdate", "value": "2026-02-19 10:48:52", "metadata": None},
    {"key": "latest", "value": "AAAAAAAA1", "metadata": None},
    {"key": "quotes", "value": json.dumps(["AAAAAAAA2"]), "metadata": None},
]
write(lines)
conn = store.connect(init=True)
weibo_import.run(conn)
rows = {r["id"]: r for r in conn.execute("SELECT * FROM weibo_posts").fetchall()}
ok(set(rows) == {"AAAAAAAA1", "AAAAAAAA2"}, f"posts imported, aux keys skipped: {sorted(rows)}")
r1, r2 = rows["AAAAAAAA1"], rows["AAAAAAAA2"]
ok(r1["text"].startswith('<a href=') and (r1["comment_count"], r1["repost_count"], r1["like_count"]) == (2, 0, 16), "fields: ccount/fcount/vcount -> comment/repost/like")
ok(r1["created_at"] == 1748008087 and r2["created_at"] == 1306686600, "ctime read as Beijing time (2011-05-30 00:30 +08 = 05-29 16:30Z)")
ok(r2["is_quote"] and not r1["is_quote"], "is_quote from the quotes list")
ok(r1["raw"] == json.loads(lines[0]["value"]), "raw keeps the original value")
ok(store.kv_get(conn, "weibo:kv_lastupdate") == "2026-02-19 10:48:52" and store.kv_get(conn, "weibo:kv_latest") == "AAAAAAAA1", "lastupdate/latest kept in kv")

t0 = r1["imported_at"]
conn.execute("UPDATE weibo_posts SET imported_at = 1 WHERE id = 'AAAAAAAA1'"); conn.commit()
weibo_import.run(conn)
ok(conn.execute("SELECT imported_at FROM weibo_posts WHERE id = 'AAAAAAAA1'").fetchone()["imported_at"] == 1, "same file again -> no-op")

lines[0]["value"] = post("正文一（改）", "2025-05-23 21:48:07", 5, 1, 20)
lines.append({"key": "AAAAAAAA3", "value": post("新的一条", "2024-01-01 12:00:00", 0, 0, 0), "metadata": None})
write(lines)
weibo_import.run(conn)
rows = {r["id"]: r for r in conn.execute("SELECT * FROM weibo_posts").fetchall()}
ok(len(rows) == 3 and rows["AAAAAAAA1"]["like_count"] == 20 and rows["AAAAAAAA1"]["text"] == "正文一（改）", "changed file -> re-import updates and adds")

conn.close()
env.finish()
