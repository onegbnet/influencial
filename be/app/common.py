"""各模块共用的小工具：日志、设置、凭证文件、时间、代码指纹。"""

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# 数据卷的挂载点。环境变量只给本地测试指到临时目录用，线上不设。
DATA = Path(os.environ.get("INFLUENCIAL_DATA", "/data"))

# 凭证文件由 运维 放进数据卷（只有容器能读），格式是一行一个 KEY=VALUE。

# 可调的设置都在这个文件里，不用环境变量：box 的环境变量只能在建容器时定，改一个就得重建容器。
# 每次用到都现读，所以 box-push 一份新的 config.json 就生效，进程不用重启。
CONFIG_FILE = Path(__file__).resolve().parent / "config.json"

# 知乎的额度按北京时间的自然日重置；中国没有夏令时，固定偏移就够，不依赖镜像里有没有 tzdata。
BEIJING = timezone(timedelta(hours=8))


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{ts} {msg}", flush=True)


_config: dict = {}
_config_err = None


def cfg(section: str, key: str):
    """读 config.json 里的一项。文件改坏了就沿用上一次读到的，免得一处笔误让所有任务停下来。"""
    global _config, _config_err
    try:
        _config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        _config_err = None
    except (OSError, ValueError) as e:
        if not _config:
            raise
        if str(e) != _config_err:
            log(f"config.json 读不了（{e}），沿用上一次读到的设置")
            _config_err = str(e)
    return _config[section][key]


def user_agent() -> str:
    """以自己的名义访问别人接口时的 User-Agent（config.json 的 instance.user_agent）。"""
    return str(cfg("instance", "user_agent"))


def now() -> int:
    return int(time.time())


def beijing_day(ts: int | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else now(), BEIJING).strftime("%Y-%m-%d")


def instance_setting(key: str, default: str) -> str:
    """config.json 的 instance 里一项可以不写的设置。"""
    try:
        return str(cfg("instance", key))
    except (OSError, KeyError):
        return default


def secrets_file() -> Path:
    """凭证文件：数据卷的 secrets/ 下，文件名由 config.json 的 instance.secrets_file 定（运维放进来的那个）。"""
    return DATA / "secrets" / instance_setting("secrets_file", "influencial.env")


def load_secrets() -> dict[str, str]:
    """读凭证文件。文件不存在就返回空表，由各任务自己决定缺凭证时怎么办。"""
    try:
        text = secrets_file().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k.strip()] = v
    return out


APP = Path(__file__).resolve().parent


def code_stamp() -> tuple:
    """/app 里 .py 文件的指纹。变了就是 box-push 推了新代码：主进程自己退出，容器的重启策略用新代码把它拉起来（box 没有 restart）。"""
    return tuple(sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in APP.glob("*.py")))
