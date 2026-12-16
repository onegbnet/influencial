"""B站视频第一 P 的 cid，视频页嵌 B站播放器用。

B站的嵌入播放器在手机上会换成手机版，地址里只有 bvid 时，手机版要先调 `x/web-interface/view` 查 aid 和 cid，
这一步被 B站风控拦掉（412）就放一段出错画面，访客看到的是「视频不见了」一类的提示；地址里带上 aid 和 cid 就不调它
（B站自己分享出来的嵌入代码也带这两样）。投稿、合集、系列的列表接口都不给 cid，所以另用 `x/player/pagelist`
按视频号一个一个取：不用签名、不用登录。视频用 bilibili 任务存的、最近一次全量列表里还在的；每个只取一次，
没取到的下一轮再取。
"""

import time

from bilibili import Blocked, Client, FetchError
from common import cfg, log, now
from store import kv_get, set_status

JOB = "bilibili_cid"
PAUSE = 1.0
RETRY = 3600


def every() -> int:
    return cfg(JOB, "every_seconds")


def fetch_cid(c: Client, bvid: str) -> int:
    pages = c.get("/x/player/pagelist", {"bvid": bvid}, f"https://www.bilibili.com/video/{bvid}")
    try:
        return int(pages[0]["cid"])
    except (IndexError, KeyError, TypeError, ValueError) as e:
        raise FetchError(f"{bvid} 的分 P 认不出来：{e!r}")


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"bilibili_cid: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    since = int(kv_get(conn, "bilibili:last_full_list_at", "0"))
    rows = conn.execute(
        "SELECT bvid FROM bilibili_videos WHERE last_seen_at >= %s AND cid IS NULL ORDER BY published_at DESC", (since,),
    ).fetchall()
    c = Client("")
    got = failed = 0
    first_error = problem = ""
    for i, row in enumerate(rows):
        if i:
            time.sleep(PAUSE)
        try:
            cid = fetch_cid(c, row["bvid"])
        except Blocked as e:
            problem = f"被 B站拦了（{e}），这一轮停下"
            break
        except FetchError as e:
            failed += 1
            first_error = first_error or str(e)
            continue
        conn.execute("UPDATE bilibili_videos SET cid = %s, cid_at = %s WHERE bvid = %s", (cid, now(), row["bvid"]))
        conn.commit()
        got += 1
    n = conn.execute("SELECT count(*) AS total, count(cid) AS with_cid FROM bilibili_videos WHERE last_seen_at >= %s",
                     (since,)).fetchone()
    message = f"B站视频 {n['total']} 个，有 cid 的 {n['with_cid']} 个（这一轮取了 {got} 个）"
    if failed:
        message += f"，{failed} 个没取到（{first_error}）"
    if problem or failed:
        _report(conn, "error", "；".join(x for x in (message, problem) if x), videos=n["with_cid"])
        return RETRY
    _report(conn, "ok", message, videos=n["with_cid"])
    return None
