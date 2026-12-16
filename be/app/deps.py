"""第三方依赖：只有 PG 驱动 psycopg。

镜像是现成的 python:3.13-slim，box 不构建镜像，所以依赖不能打进镜像。这里按写死的地址和 sha256
从 PyPI 下载 wheel、核对后解压到数据卷，重启时复用；要升级就改下面的清单再 box-push，不用重建容器。
wheel 只是 zip，解压就能用，所以不依赖 pip（工作台上没有 pip，测试走同一套）。
"""

import hashlib
import io
import json
import platform
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

_PY = "https://files.pythonhosted.org/packages"
# 只配 CPython 3.13（镜像 python:3.13-slim 和工作台都是 3.13），两种架构。
WHEELS = {
    "any": [
        (f"{_PY}/4e/de/748bd7609c71cae5d737f0ba9192f19329f70180ecda8fff3cac02c5abe3/psycopg-3.3.6-py3-none-any.whl",
         "a1db9f7148b06a28606767efaca51fa6f9398c5c0a3810519be69d7000bdb631"),
    ],
    "x86_64": [
        (f"{_PY}/de/b0/c6f8a0585a5dacbea74e130bcfc66629390e8f5bbc79d2a8e806e8952150/"
         "psycopg_binary-3.3.6-cp313-cp313-manylinux2014_x86_64.manylinux_2_17_x86_64.whl",
         "cec5ea900390897d0b46130f60bc2883bf19c314f9044235217c8be88b0ef269"),
    ],
    "aarch64": [
        (f"{_PY}/e2/fc/c3a7a8bbef7e945ec584ac61d460a612363ea398511cd0e220242b1d69f1/"
         "psycopg_binary-3.3.6-cp313-cp313-manylinux_2_27_aarch64.manylinux_2_28_aarch64.whl",
         "98c02090d88f2ebc0ec1e8da538f77d225ce0fffecf372aa39262e62a1b054ef"),
    ],
}


def _wanted() -> list[tuple[str, str]]:
    if sys.version_info[:2] != (3, 13):
        raise RuntimeError(f"依赖清单只配了 Python 3.13，现在是 {platform.python_version()}")
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    if arch not in WHEELS:
        raise RuntimeError(f"依赖清单没有这个架构：{arch}")
    return WHEELS["any"] + WHEELS[arch]


def ensure(target: Path) -> None:
    """保证 target 里装着清单上的 wheel，并把它加进 sys.path。清单没变就什么都不下。"""
    wanted = _wanted()
    stamp = hashlib.sha256(json.dumps(wanted).encode()).hexdigest()
    marker = target / ".installed"
    if not (marker.exists() and marker.read_text() == stamp):
        staging = target.with_name(target.name + ".new")
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        for url, sha in wanted:
            with urllib.request.urlopen(url, timeout=120) as resp:
                blob = resp.read()
            if hashlib.sha256(blob).hexdigest() != sha:
                raise RuntimeError(f"{url.rsplit('/', 1)[-1]} 的 sha256 和清单不符")
            zipfile.ZipFile(io.BytesIO(blob)).extractall(staging)
        (staging / ".installed").write_text(stamp)
        shutil.rmtree(target, ignore_errors=True)
        staging.rename(target)
    if str(target) not in sys.path:
        sys.path.insert(0, str(target))
