"""豆瓣：所有者的标记（想看/在看/看过，豆瓣叫 mark / doing / done）。

用豆瓣移动版网页取数的接口（rexxar）的 user/{user}/interests，跟评论一样不用登录、只要带 m.douban.com 的来源页。
列表每条带标记时间、打的星、短评、标签和条目的摘要（标题、年份、封面、导演演员……），不逐个去取条目页。
电影和剧集在豆瓣是同一类（type=movie），条目的 subtype 分 movie / tv。封面由这边下载存着（豆瓣图床认来源页）。
豆瓣回 403、412、418、429 这类拒绝时整轮停下，等常规间隔再来，不在这一轮里重试。
列表里固定有几条豆瓣不给，一页要得多了还会卡住，取法见 fetch_status。
"""

import json
import re
import time
from datetime import datetime

import douban
from common import BEIJING, cfg, log, now
from store import kv_set, set_status

JOB = "douban_interests"
LIST_URL = "https://m.douban.com/rexxar/api/v2/user/{user}/interests?type={kind}&status={status}&start={start}&count={count}"
REFERER = "https://m.douban.com/"
# 一页要 20 条：要得多了豆瓣偶尔整页卡住（见 fetch_status）。
PAGE = 20
# 翻页的保险：一种标记翻到这么多页还没完，就是接口的总数不对劲了。
MAX_PAGES = 100
LIMIT = 4 << 20
MAX_COVER_BYTES = 2 << 20
# 取不到（连不上、响应认不出来）时隔多久再试；被拒绝时不用它，等常规间隔。
RETRY = 3600
REFUSED = {403, 412, 418, 429}
KIND_LABEL = {"movie": "影视", "book": "书", "music": "音乐"}
STATUS_LABEL = {"mark": "想", "doing": "在", "done": "过"}


class Refused(douban.FetchError):
    """豆瓣拒绝了请求（多半是嫌请求太多）：这一轮到此为止。"""


class NotJSON(douban.FetchError):
    """响应解析不了。豆瓣偶尔把响应传到一半就断开（2026-12-15 见过一次，截在一个 \\u 转义中间），同一页再取一次多半就好。"""


def every() -> int:
    return cfg(JOB, "every_seconds")


def _refused(e: douban.FetchError) -> bool:
    m = re.match(r"HTTP (\d{3})", str(e))
    return bool(m) and int(m.group(1)) in REFUSED


def _get(url: str, referer: str, limit: int) -> bytes:
    try:
        return douban._get(url, referer=referer, limit=limit)
    except douban.FetchError as e:
        if _refused(e):
            raise Refused(str(e)) from e
        raise


def _json(url: str) -> dict:
    try:
        return json.loads(_get(url, REFERER, LIMIT))
    except ValueError as e:
        raise NotJSON(f"不是 JSON：{url}（{e}）")


def _page(url: str, pause: float) -> dict:
    """取一页列表；解析不了就停一下、同一页再取一次，还不行才算失败。"""
    try:
        return _json(url)
    except NotJSON:
        time.sleep(pause)
        return _json(url)


def _ts(s: str) -> int:
    """豆瓣给的是北京时间的 YYYY-MM-DD HH:MM:SS。"""
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BEIJING).timestamp())


def _interest(it: dict, kind: str) -> dict:
    s = it["subject"]
    pic = s.get("pic") or {}
    return {
        "id": str(it["id"]),
        "kind": kind,
        "subtype": s.get("subtype") or s.get("type") or kind,
        "status": it["status"],
        "subject_id": str(s["id"]),
        "title": s.get("title") or "",
        "year": str(s.get("year") or ""),
        "url": s.get("url") or "",
        "created_at": _ts(it["create_time"]),
        "rating": (it.get("rating") or {}).get("value"),
        "comment": it.get("comment") or "",
        "tags": it.get("tags") or [],
        "cover_url": pic.get("large") or s.get("cover_url") or "",
        "subject": s,
        "raw": it,
    }


def _list_page(url: str, kind: str, pause: float) -> tuple[list[dict], int]:
    d = _page(url, pause)
    try:
        return [_interest(it, kind) for it in d["interests"]], int(d["total"])
    except (KeyError, TypeError, ValueError) as e:
        raise douban.FetchError(f"列表认不出来：{e!r}")


def fetch_status(user: str, kind: str, status: str, pause: float) -> tuple[list[dict], int, list[tuple[int, int, str]]]:
    """一种标记（如看过的影视）的全部、豆瓣报的总数，和没取到的那几页（起点、条数、原因）。

    这个接口有两个毛病：一页里固定有几条不给（多半是下架、屏蔽了的条目，怎么分页都拿不到）；
    一次要的条数多了，偶尔整页卡住、或者只回一部分（2026-12-15 一页 50 条时见过）。所以页取得小，
    回少了停一下、同一页再取一次，两次的合起来；卡住取不到的那一页跳过、记下来，接着往后翻。
    第一页就取不到时连总数都不知道，整种算失败。"""
    out, seen, skipped = [], set(), []
    start, total = 0, None
    for page in range(MAX_PAGES):
        if page:
            time.sleep(pause)
        url = LIST_URL.format(user=user, kind=kind, status=status, start=start, count=PAGE)
        try:
            items, total = _list_page(url, kind, pause)
        except Refused:
            raise
        except douban.FetchError as e:
            if total is None:
                raise douban.FetchError(f"{KIND_LABEL.get(kind, kind)}的「{status}」列表：{e}")
            skipped.append((start, min(PAGE, total - start), str(e)))
            items = []
        else:
            if len(items) < min(PAGE, total - start):
                time.sleep(pause)
                try:
                    items += _list_page(url, kind, pause)[0]
                except Refused:
                    raise
                except douban.FetchError:
                    pass
        for it in items:
            if it["id"] not in seen:
                seen.add(it["id"])
                out.append(it)
        start += PAGE
        if start >= total:
            return out, total, skipped
    raise douban.FetchError(f"{KIND_LABEL.get(kind, kind)}的「{status}」列表翻了 {MAX_PAGES} 页还没到头")


def save(conn, interests: list[dict], seen_at: int) -> None:
    for r in interests:
        conn.execute(
            """INSERT INTO douban_interests (id, kind, subtype, status, subject_id, title, year, url, created_at, rating,
                                             comment, tags, cover_url, subject, raw, first_seen_at, last_seen_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET
                 kind = excluded.kind, subtype = excluded.subtype, status = excluded.status,
                 subject_id = excluded.subject_id, title = excluded.title, year = excluded.year, url = excluded.url,
                 created_at = excluded.created_at, rating = excluded.rating, comment = excluded.comment,
                 tags = excluded.tags, cover_url = excluded.cover_url, subject = excluded.subject, raw = excluded.raw,
                 last_seen_at = excluded.last_seen_at""",
            (r["id"], r["kind"], r["subtype"], r["status"], r["subject_id"], r["title"], r["year"], r["url"],
             r["created_at"], r["rating"], r["comment"], json.dumps(r["tags"], ensure_ascii=False), r["cover_url"],
             json.dumps(r["subject"], ensure_ascii=False), json.dumps(r["raw"], ensure_ascii=False), seen_at, seen_at),
        )
    conn.commit()


def fetch_covers(conn, seen_at: int) -> tuple[int, str]:
    """下载还没有、或者豆瓣换掉了的封面。被拒绝就停下，剩下的下一轮再下。返回下了几张和一句附注。"""
    rows = conn.execute(
        """SELECT id, kind, cover_url FROM douban_interests
           WHERE cover_url <> '' AND cover_fetched IS DISTINCT FROM cover_url AND last_seen_at >= %s
           ORDER BY created_at DESC""",
        (seen_at,),
    ).fetchall()
    got, errors = 0, []
    for row in rows:
        try:
            data = _get(row["cover_url"], f"https://{row['kind']}.douban.com/", MAX_COVER_BYTES)
        except Refused as e:
            errors.append(f"豆瓣拒绝了，停下：{e}")
            break
        except douban.FetchError as e:
            errors.append(str(e))
            continue
        size = douban.jpeg_size(data)
        if not size:
            errors.append(f"{row['cover_url']} 不是认得出尺寸的 JPEG")
            continue
        conn.execute("""UPDATE douban_interests SET cover = %s, cover_fetched = %s, cover_width = %s, cover_height = %s
                        WHERE id = %s""", (data, row["cover_url"], size[0], size[1], row["id"]))
        conn.commit()
        got += 1
        time.sleep(douban.PAUSE)
    return got, (f"；{len(errors)} 张封面没下成，如 {errors[0]}" if errors else "")


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"douban_interests: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    """跑一轮。按常规间隔再跑就返回 None；要另定重试时间就返回多少秒后再跑。

    每翻完一种就存下来。有一种整个没取到，一小时后再来一轮；只是跳过了几页的，等常规间隔（下一轮）再补，
    不为几页一小时一小时地把整份列表重翻。两种情况都不算取过全量：没拿到的那些不能当成已经删了。"""
    started = now()
    user = str(cfg(JOB, "user"))
    pause = float(cfg(JOB, "pause_seconds"))
    # 一轮开始时读一次，整轮都用这一份：中途改了 config.json 也不会前后对不上。
    types, statuses = list(cfg(JOB, "types")), list(cfg(JOB, "statuses"))
    stored, counts, failed, skipped = 0, {}, [], []
    for kind in types:
        for status in statuses:
            if counts or failed:
                time.sleep(pause)
            label = f"{KIND_LABEL.get(kind, kind)}「{STATUS_LABEL.get(status, status)}」"
            try:
                got, total, gaps = fetch_status(user, kind, status, pause)
            except Refused as e:
                _report(conn, "error", f"豆瓣拒绝了，这一轮停下：{e}")
                return None
            except douban.FetchError as e:
                failed.append(f"{label}整个没取到（{e}）")
                continue
            save(conn, got, started)
            stored += len(got)
            counts[(kind, status)] = (len(got), total, sum(n for _, n, _ in gaps))
            skipped += [f"{label}第 {a + 1}–{a + n} 条（{why}）" for a, n, why in gaps]
    if not failed and not skipped:
        kv_set(conn, "douban_interests:last_full_list_at", started)
    got, note = fetch_covers(conn, started)
    missing = conn.execute(
        """SELECT COUNT(*) AS n FROM douban_interests
           WHERE last_seen_at >= %s AND cover_url <> '' AND cover_fetched IS DISTINCT FROM cover_url""",
        (started,),
    ).fetchone()["n"]
    parts = []
    for kind in types:
        per = [f"{STATUS_LABEL.get(s, s)} {counts[(kind, s)][0]}" for s in statuses if (kind, s) in counts]
        if per:
            parts.append(f"{KIND_LABEL.get(kind, kind)}（{'、'.join(per)}）")
    hidden = sum(max(t - n - gap, 0) for n, t, gap in counts.values())
    hidden_note = f"，另有 {hidden} 条豆瓣不给" if hidden else ""
    message = f"标记 {stored} 条：{'；'.join(parts) or '无'}{hidden_note}；本轮下封面 {got} 张{note}"
    problems = failed + skipped
    if problems:
        more = f"等 {len(problems)} 处" if len(problems) > 1 else ""
        _report(conn, "error", f"{message}。没取全：{problems[0]}{more}", interests=stored, hidden=hidden,
                covers_missing=missing)
        return RETRY if failed else None
    _report(conn, "ok", message, interests=stored, hidden=hidden, covers_missing=missing)
    return None
