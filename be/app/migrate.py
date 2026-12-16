"""一次性：把用 SQLite 时抓到的数据（/data/ognb.db）搬进 PG。

全文是花知乎额度取来的，不能丢了重抓。搬完逐行核对，核对不过就抛错、不记"已搬"，主进程不开工，
重启后再试——这样抓取任务永远不会在没搬完的库上写东西。SQLite 文件原样留着，不删。
"""

import hashlib
import sqlite3

from common import DATA, log, now
from store import kv_get, kv_set
from zhihu import content_id

SQLITE = DATA / "ognb.db"
DONE_KEY = "migrated_from_sqlite"
COLS = ("url", "content_type", "title", "summary", "created_at", "like_count", "comment_count", "favorite_count",
        "first_seen_at", "last_seen_at", "body", "body_fetched_at", "body_error")
# 调度和额度计数也搬，不然换库那天会多取一轮全文、多跑一轮列表。
KV_KEYS = ("zhihu:body_day", "zhihu:body_used", "zhihu:last_full_list_at", "last_run:zhihu", "retry_at:zhihu")


def _digest(rows) -> str:
    h = hashlib.sha256()
    for r in sorted(rows):
        h.update(repr(r).encode())
    return h.hexdigest()


def run(conn) -> None:
    if kv_get(conn, DONE_KEY) is not None:
        return
    conn.commit()
    if not SQLITE.exists():
        kv_set(conn, DONE_KEY, f"{now()} 没有 SQLite 库，不用搬")
        return

    src = sqlite3.connect(SQLITE)
    try:
        rows = [tuple(r) for r in src.execute(f"SELECT {', '.join(COLS)} FROM zhihu_contents")]
        kvs = src.execute(
            f"SELECT key, value FROM kv WHERE key IN ({', '.join('?' * len(KV_KEYS))})", KV_KEYS
        ).fetchall()
    finally:
        src.close()

    with conn.transaction():
        for r in rows:
            conn.execute(
                f"INSERT INTO zhihu_contents (id, {', '.join(COLS)}) VALUES (%s{', %s' * len(COLS)}) "
                "ON CONFLICT (id) DO NOTHING",
                (content_id(r[1], r[0]), *r),
            )
        for k, v in kvs:
            conn.execute("INSERT INTO kv (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING", (k, v))

    got = [
        tuple(r[c] for c in COLS)
        for r in conn.execute(
            f"SELECT {', '.join(COLS)} FROM zhihu_contents WHERE url = ANY(%s)", ([r[0] for r in rows],)
        ).fetchall()
    ]
    conn.commit()
    if len(got) != len(rows) or _digest(got) != _digest(rows):
        raise RuntimeError(f"SQLite → PG 核对不过：SQLite {len(rows)} 行，PG 里对上链接的 {len(got)} 行，或内容不一致")
    bodies = sum(1 for r in rows if r[COLS.index("body")] is not None)
    kv_set(conn, DONE_KEY, f"{now()} rows={len(rows)} bodies={bodies} digest={_digest(rows)[:16]}")
    log(f"migrate: SQLite 的 {len(rows)} 条（含全文 {bodies} 篇）已搬进 PG，逐行核对一致")
