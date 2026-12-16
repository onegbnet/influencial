"""ognb 的接口进程：只提供 HTTP API（api.py），不抓取。抓取是另一个容器（main.py）。

只读数据源库（抓取写的那个），读写各站点自己的库（访问统计、后台设置）；另有一个线程把访问统计转发给站外统计（forward.py）。容器里的卷和"代码变了就退出"的做法跟 main.py 一样。
"""

import os
import signal
import sys
import time

import deps
from common import DATA, code_stamp, log

deps.ensure(DATA / "pylib")

import api  # noqa: E402  依赖要先由 deps 装好
import forward  # noqa: E402
import store  # noqa: E402

TICK = 30


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    stamp = code_stamp()
    log(f"ognb 接口进程启动（uid {os.getuid()}）")

    waiting = False
    while not store.has_handle():
        if not waiting:
            log("凭证文件里还没有数据源库的句柄（PGHOST 等），等运维放进来")
            waiting = True
        if code_stamp() != stamp:
            return 0
        time.sleep(60)

    api.start()
    forward.start()
    while True:
        if code_stamp() != stamp:
            log("代码变了，退出，由容器用新代码重启")
            return 0
        time.sleep(TICK)


if __name__ == "__main__":
    sys.exit(main())
