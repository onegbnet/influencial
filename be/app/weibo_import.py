"""把 运维从 Cloudflare KV「weibo」导出的文件导进 PG（weibo_posts）。

导出文件由运维生成（一行一个 {"key", "value", "metadata"}，value 是原字符串），放进数据卷的 IMPORT_FILE。
文件的 sha256 和上次导入的不一样就导一次：同一条微博按 id 更新，不删库里已有的。导完逐条核对，
核对不过就抛错、不记「已导入」，主进程不开工，下次启动再试。微博 KV 已经不再更新，平时这一步什么都不做。
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone

from common import DATA, log, now
from store import kv_get, kv_set

IMPORT_FILE = DATA / "import" / "weibo-kv.jsonl"
DONE_KEY = "weibo:imported_sha256"
AUX_KEYS = ("lastupdate", "latest", "quotes")
BEIJING = timezone(timedelta(hours=8))


def _ts(ctime: str) -> int:
    # KV 里的 ctime 形如 "2025-05-23 21:48:07"，是微博显示的北京时间。
    return int(datetime.strptime(ctime, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BEIJING).timestamp())


def run(conn) -> None:
    if not IMPORT_FILE.exists():
        return
    blob = IMPORT_FILE.read_bytes()
    sha = hashlib.sha256(blob).hexdigest()
    if kv_get(conn, DONE_KEY) == sha:
        return
    conn.commit()

    rows = [json.loads(line) for line in blob.decode("utf-8").splitlines() if line.strip()]
    aux = {r["key"]: r["value"] for r in rows if r["key"] in AUX_KEYS}
    posts = {r["key"]: json.loads(r["value"]) for r in rows if r["key"] not in AUX_KEYS}
    quotes = set(json.loads(aux.get("quotes", "[]")))
    t = now()

    with conn.transaction():
        for pid, v in posts.items():
            conn.execute(
                """INSERT INTO weibo_posts (id, text, created_at, comment_count, repost_count, like_count, is_quote, raw, imported_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET
                     text = excluded.text, created_at = excluded.created_at, comment_count = excluded.comment_count,
                     repost_count = excluded.repost_count, like_count = excluded.like_count,
                     is_quote = excluded.is_quote, raw = excluded.raw, imported_at = excluded.imported_at""",
                (pid, v["text"], _ts(v["ctime"]), int(v["ccount"]), int(v["fcount"]), int(v["vcount"]),
                 pid in quotes, json.dumps(v, ensure_ascii=False), t),
            )
        for k in ("lastupdate", "latest"):
            if k in aux:
                conn.execute("INSERT INTO kv (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                             (f"weibo:kv_{k}", aux[k]))

    got = {r["id"]: r for r in conn.execute(
        "SELECT id, text, created_at, comment_count, repost_count, like_count, is_quote, raw FROM weibo_posts WHERE id = ANY(%s)",
        (list(posts),)).fetchall()}
    conn.commit()
    bad = [pid for pid, v in posts.items()
           if pid not in got or got[pid]["raw"] != v or got[pid]["text"] != v["text"]
           or got[pid]["created_at"] != _ts(v["ctime"]) or got[pid]["comment_count"] != int(v["ccount"])
           or got[pid]["repost_count"] != int(v["fcount"]) or got[pid]["like_count"] != int(v["vcount"])
           or got[pid]["is_quote"] != (pid in quotes)]
    if bad or not quotes <= set(posts):
        raise RuntimeError(f"微博导入核对不过：{len(bad)} 条不一致（如 {bad[:3]}），quotes 里有 {len(quotes - set(posts))} 个 id 不在微博里")
    kv_set(conn, DONE_KEY, sha)
    log(f"weibo_import: {len(posts)} 条微博（语录 {len(quotes)} 条）已导入 PG，逐条核对一致，文件 sha256 {sha[:16]}")
