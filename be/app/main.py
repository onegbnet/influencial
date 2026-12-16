"""ognb 的抓取进程（数据源）：按时间表轮流跑各平台的抓取任务，只写数据源库。HTTP API 是另一个容器（serve.py）。

/app 是代码卷（box-push 推进来），/data 是数据卷。box 没有 restart 命令，
所以主进程发现 /app 里的代码变了就自己退出，容器的重启策略（always）会马上用新代码把它拉起来。
"""

import os
import signal
import sys
import time

import deps
from common import DATA, cfg, code_stamp, log, now

deps.ensure(DATA / "pylib")

import psycopg  # noqa: E402  依赖要先由 deps 装好

import douban  # noqa: E402
import douban_login  # noqa: E402
import bilibili  # noqa: E402
import bilibili_cid  # noqa: E402
import bilibili_login  # noqa: E402
import douban_reviews  # noqa: E402
import douban_interests  # noqa: E402
import flickr  # noqa: E402
import flickr_details  # noqa: E402
import github  # noqa: E402
import inbox  # noqa: E402
import commons  # noqa: E402
import instagram  # noqa: E402
import instagram_login  # noqa: E402
import piwigo  # noqa: E402
import mediawiki  # noqa: E402
import migrate  # noqa: E402
import wechat  # noqa: E402
import weibo_import  # noqa: E402
import wordpress  # noqa: E402
import youtube  # noqa: E402
import store  # noqa: E402
import telegram  # noqa: E402
import zhihu  # noqa: E402
import zhihu_video  # noqa: E402
import zhihu_login  # noqa: E402

JOBS = {zhihu.JOB: zhihu, douban.JOB: douban, douban_login.JOB: douban_login, douban_reviews.JOB: douban_reviews, douban_interests.JOB: douban_interests, flickr.JOB: flickr, flickr_details.JOB: flickr_details,
        bilibili.JOB: bilibili, bilibili_cid.JOB: bilibili_cid, bilibili_login.JOB: bilibili_login, youtube.JOB: youtube,
        zhihu_video.JOB: zhihu_video, zhihu_login.JOB: zhihu_login, instagram.JOB: instagram, instagram_login.JOB: instagram_login, wechat.JOB: wechat, wordpress.JOB: wordpress, mediawiki.JOB: mediawiki,
        github.JOB: github, commons.JOB: commons, piwigo.JOB: piwigo}
TICK = 30
# 抓取进程自己在状态里的名字：每轮写一次心跳，接口那边看它的时间就知道抓取进程还活着（后台超过 30 分钟没心跳就标出来）。
SELF = "store"


def is_due(conn, name: str, job) -> bool:
    """任务另定了重试时间就按它；否则按上次跑的时间加 config.json 里现在的间隔算，改了间隔不用等旧的时间表走完。"""
    retry = store.kv_get(conn, f"retry_at:{name}")
    if retry is not None:
        return now() >= int(retry)
    return now() >= int(store.kv_get(conn, f"last_run:{name}", "0")) + job.every()


def run_job(conn, name: str, job) -> None:
    started = now()
    try:
        delay = job.run(conn)
    except psycopg.OperationalError:
        raise
    except Exception as e:
        # 一个任务出了没料到的错，不能拖垮整个进程和别的任务。
        conn.rollback()
        log(f"{name}: 未预期的错误 {e!r}")
        store.set_status(conn, name, "error", f"未预期的错误：{e!r}"[:500])
        delay = 1800
    if delay is None:
        store.kv_set(conn, f"last_run:{name}", started)
        store.kv_del(conn, f"retry_at:{name}")
    else:
        store.kv_set(conn, f"retry_at:{name}", now() + delay)


_schedule_errors: dict[str, str] = {}


def is_off(name: str) -> bool:
    """config.json 里这个任务写了 "off": true 就停着不跑（现读，改了不用重启）。"""
    try:
        return bool(cfg(name, "off"))
    except KeyError:
        return False


_off: set[str] = set()


def tick(conn) -> None:
    for name, job in JOBS.items():
        if is_off(name):
            if name not in _off:
                log(f"{name}: 已停用")
                store.set_status(conn, name, "off", "已停用（config.json）")
                _off.add(name)
            continue
        _off.discard(name)
        try:
            due = is_due(conn, name, job)
        except psycopg.OperationalError:
            raise
        except Exception as e:
            # 比如 config.json 里少了这个任务的键：这个任务先停着，别让整个进程崩掉。
            conn.rollback()
            msg = f"排不了时间：{e!r}"[:500]
            if _schedule_errors.get(name) != msg:
                log(f"{name}: {msg}")
                store.set_status(conn, name, "error", msg)
                _schedule_errors[name] = msg
            continue
        _schedule_errors.pop(name, None)
        if due:
            run_job(conn, name, job)


def main() -> int:
    # 容器里本进程是 PID 1，不装处理函数的话 SIGTERM 会被忽略，停容器要白等到被强杀。
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    stamp = code_stamp()
    log(f"ognb 抓取进程启动（uid {os.getuid()}），任务：{', '.join(JOBS)}")

    waiting = False
    while not store.has_handle():
        if not waiting:
            log("凭证文件里还没有 PG 句柄（PGHOST 等），等运维放进来")
            waiting = True
        if code_stamp() != stamp:
            return 0
        time.sleep(60)

    conn = store.connect(init=True)
    store.prune_status(conn, {*JOBS, SELF, telegram.JOB})
    migrate.run(conn)
    weibo_import.run(conn)
    douban.fill_sizes(conn)
    # 后台填凭据、扫码登录经接口进程转到这里（inbox.py）。
    inbox.start(conn)
    # 对话框的 Telegram 机器人一直开着收消息（长轮询），不是定时任务，自己一个线程、自己的库连接。
    telegram.start()
    store.set_status(conn, SELF, "ok", "抓取进程在跑")

    while True:
        try:
            # 每轮前后各写一次心跳：一轮知乎抓取可能要十几分钟，中间不更新，接口那边按「30 分钟没心跳」判它停了。
            store.set_status(conn, SELF, "ok", "抓取进程在跑")
            tick(conn)
            store.set_status(conn, SELF, "ok", "抓取进程在跑")
        except psycopg.OperationalError as e:
            # PG 重启或网络断了：等一会儿重连，不让整个进程退出。
            log(f"PG 连接出错，30 秒后重连：{e}")
            time.sleep(30)
            try:
                conn.close()
                conn = store.connect()
                log("PG 已重新连上")
            except psycopg.OperationalError:
                pass
        if code_stamp() != stamp:
            log("代码变了，退出，由容器用新代码重启")
            return 0
        time.sleep(TICK)


if __name__ == "__main__":
    sys.exit(main())
