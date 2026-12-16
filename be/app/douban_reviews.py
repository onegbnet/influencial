"""豆瓣：所有者写的评论（书评、影评、乐评），前端「动态」栏里豆瓣那一格用。

用的是豆瓣移动版网页取数的接口（rexxar），不用登录，只要带上 m.douban.com 的来源页（不带回 400）。
列表接口按类型给标题、约 450 字的纯文本摘要、打的星、有用数和回应数；全文（HTML）要逐篇另取。
豆瓣不给看的评论（单篇接口回「没有访问该内容的权限」）还算在列表的总数里、也占着翻页的位置，只是不返回，
所以翻页按请求的条数往后翻，不按拿到的条数；拿到的篇数比豆瓣报的总数少是正常的，见 run 里的状态。
"""

import json
import time
from datetime import datetime

import douban
from common import BEIJING, cfg, log, now
from store import kv_set, set_status

JOB = "douban_reviews"
LIST_URL = "https://m.douban.com/rexxar/api/v2/user/{user}/reviews?type={kind}&start={start}&count={count}"
REVIEW_URL = "https://m.douban.com/rexxar/api/v2/review/{id}"
REFERER = "https://m.douban.com/"
PAGE = 50
# 翻页的保险：一类评论翻到这么多页还没完，就是接口的总数不对劲了。
MAX_PAGES = 100
LIMIT = 4 << 20
# 全文一篇篇取，中间停一下。
PAUSE = 1.0
# 取不到时隔多久再试，不等常规间隔。
RETRY = 3600
KIND_LABEL = {"book": "书评", "movie": "影评", "music": "乐评"}


def every() -> int:
    return cfg(JOB, "every_seconds")


def _json(url: str) -> dict:
    try:
        return json.loads(douban._get(url, referer=REFERER, limit=LIMIT))
    except ValueError as e:
        raise douban.FetchError(f"不是 JSON：{url}（{e}）")


def _ts(s: str) -> int:
    """豆瓣给的是北京时间的 YYYY-MM-DD HH:MM:SS。"""
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BEIJING).timestamp())


def _review(r: dict, kind: str) -> dict:
    s = r.get("subject") or {}
    return {
        "id": str(r["id"]),
        "kind": kind,
        "url": r["url"],
        "title": r["title"],
        "summary": r.get("abstract") or "",
        "created_at": _ts(r["create_time"]),
        # 没改过的评论 edit_time 是 null，用发表时间顶上；它一变就重取全文。
        "edited": r.get("edit_time") or r["create_time"],
        "rating": (r.get("rating") or {}).get("value"),
        "useful_count": int(r.get("useful_count") or 0),
        "comment_count": int(r.get("comments_count") or 0),
        "subject_id": str(s.get("id") or ""),
        "subject_title": s.get("title") or "",
        "raw": r,
    }


def fetch_kind(user: str, kind: str) -> tuple[list[dict], int]:
    """一类评论的全部（拿得到的），和豆瓣报的总数。"""
    out, start = [], 0
    for _ in range(MAX_PAGES):
        d = _json(LIST_URL.format(user=user, kind=kind, start=start, count=PAGE))
        try:
            total = int(d["total"])
            out += [_review(r, kind) for r in d["reviews"]]
        except (KeyError, TypeError, ValueError) as e:
            raise douban.FetchError(f"{KIND_LABEL.get(kind, kind)}列表的响应认不出来：{e!r}")
        start += PAGE
        if start >= total:
            return out, total
    raise douban.FetchError(f"{KIND_LABEL.get(kind, kind)}列表翻了 {MAX_PAGES} 页还没到头")


def save(conn, reviews: list[dict], seen_at: int) -> None:
    for r in reviews:
        conn.execute(
            """INSERT INTO douban_reviews (id, kind, url, title, summary, created_at, edited, rating, useful_count,
                                           comment_count, subject_id, subject_title, raw, first_seen_at, last_seen_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET
                 kind = excluded.kind, url = excluded.url, title = excluded.title, summary = excluded.summary,
                 created_at = excluded.created_at, edited = excluded.edited, rating = excluded.rating,
                 useful_count = excluded.useful_count, comment_count = excluded.comment_count,
                 subject_id = excluded.subject_id, subject_title = excluded.subject_title, raw = excluded.raw,
                 last_seen_at = excluded.last_seen_at""",
            (r["id"], r["kind"], r["url"], r["title"], r["summary"], r["created_at"], r["edited"], r["rating"],
             r["useful_count"], r["comment_count"], r["subject_id"], r["subject_title"],
             json.dumps(r["raw"], ensure_ascii=False), seen_at, seen_at),
        )
    conn.commit()


def fetch_contents(conn, seen_at: int) -> tuple[int, str]:
    """给还没有全文、或者豆瓣上改过的评论取全文，返回取了几篇和一句附注。"""
    rows = conn.execute(
        """SELECT id, edited FROM douban_reviews
           WHERE last_seen_at >= %s AND content_for IS DISTINCT FROM edited ORDER BY created_at DESC""",
        (seen_at,),
    ).fetchall()
    got, errors = 0, []
    for row in rows:
        try:
            d = _json(REVIEW_URL.format(id=row["id"]))
            content = d["content"]
            if not isinstance(content, str):
                raise douban.FetchError(f"评论 {row['id']} 的全文不是字符串")
        except douban.FetchError as e:
            errors.append(str(e))
            continue
        except (KeyError, TypeError) as e:
            errors.append(f"评论 {row['id']} 的响应里没有全文：{e!r}")
            continue
        conn.execute("UPDATE douban_reviews SET content = %s, content_for = %s WHERE id = %s",
                     (content, row["edited"], row["id"]))
        conn.commit()
        got += 1
        time.sleep(PAUSE)
    return got, (f"；{len(errors)} 篇全文没取到，如 {errors[0]}" if errors else "")


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"douban_reviews: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    """跑一轮。按常规间隔再跑就返回 None；要另定重试时间就返回多少秒后再跑。"""
    started = now()
    user = str(cfg(JOB, "user"))
    reviews, counts, totals = [], {}, 0
    try:
        for kind in cfg(JOB, "types"):
            got, total = fetch_kind(user, kind)
            reviews += got
            counts[kind] = len(got)
            totals += total
    except douban.FetchError as e:
        # 有一类没取全就不算取过全量：没拿到的那些不能当成已经删了。
        _report(conn, "error", f"取评论列表失败：{e}")
        return RETRY
    save(conn, reviews, started)
    kv_set(conn, "douban_reviews:last_full_list_at", started)
    got, note = fetch_contents(conn, started)
    missing = conn.execute(
        "SELECT COUNT(*) AS n FROM douban_reviews WHERE last_seen_at >= %s AND content_for IS DISTINCT FROM edited",
        (started,),
    ).fetchone()["n"]
    by_kind = "、".join(f"{KIND_LABEL.get(k, k)} {n}" for k, n in counts.items())
    hidden = f"，另有 {totals - len(reviews)} 篇豆瓣不公开" if totals > len(reviews) else ""
    _report(conn, "ok", f"评论 {len(reviews)} 篇（{by_kind}）{hidden}；本轮取全文 {got} 篇{note}",
            reviews=len(reviews), hidden=totals - len(reviews), contents_missing=missing)
    # 有全文没取到就过一会儿再试，不等常规间隔。
    return RETRY if missing else None
