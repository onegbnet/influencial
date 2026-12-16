"""测试共用：连工作台上的 PG 测试库，每次跑用一个临时 schema，跑完删掉，不碰库里别的东西。

测试库句柄是一个文件（一行一个 KEY=VALUE 的 PG* 变量），默认 ~/.config/后端/pg-test.env，环境变量 INFLUENCIAL_TEST_PG 可以指到别处。只读进本进程的环境变量交给 libpq，
不复制到别处，也不打印。依赖装在 INFLUENCIAL_TEST_PYLIB（默认 ~/.cache/后端/pylib）。
"""

import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent / "app"
HANDLE = Path(os.environ.get("INFLUENCIAL_TEST_PG") or Path.home() / ".config" / "后端" / "pg-test.env")
PYLIB = Path(os.environ.get("INFLUENCIAL_TEST_PYLIB") or Path.home() / ".cache" / "后端" / "pylib")


class Env:
    def __init__(self):
        if not HANDLE.exists():
            print(f"缺测试库句柄 {HANDLE}（见本文件开头）", file=sys.stderr)
            sys.exit(2)
        for line in HANDLE.read_text(encoding="utf-8").splitlines():
            k, _, v = line.strip().partition("=")
            if k.startswith("PG") and v:
                os.environ[k] = v.strip().strip("'\"")
        self.data = Path(tempfile.mkdtemp(prefix="influencial-test-"))
        self.schema = f"influencial_test_{uuid.uuid4().hex[:12]}"
        os.environ["INFLUENCIAL_DATA"] = str(self.data)
        os.environ["PGOPTIONS"] = f"-c search_path={self.schema}"
        sys.path.insert(0, str(APP))
        import deps
        deps.ensure(PYLIB)
        import common
        common.CONFIG_FILE = APP / "config.example.json"
        # main.py 会对 <数据目录>/pylib 再 ensure 一次，指过去免得每次测试都重新下载
        (self.data / "pylib").symlink_to(PYLIB)
        import psycopg
        with psycopg.connect(autocommit=True) as c:
            c.execute(f"CREATE SCHEMA {self.schema}")
        self.schemas = [self.schema]
        self.failed = []

    def extra_schema(self, prefix: str = "PROD_") -> str:
        """再建一个临时 schema（当某个站点的库用），跑完一起删掉。返回凭证文件里要写的那几行句柄。"""
        import psycopg
        name = f"influencial_test_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(autocommit=True) as c:
            c.execute(f"CREATE SCHEMA {name}")
        self.schemas.append(name)
        lines = [f"{prefix}{k}={os.environ[k]}" for k in ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD") if os.environ.get(k)]
        return "\n".join(lines) + f"\n{prefix}PGOPTIONS=-c search_path={name}\n"

    def source_readonly(self) -> str:
        """凭证文件里给数据源库的 PGOPTIONS：接口进程线上拿只读角色连数据源库，测试里用只读事务模拟——
        API 的任何路径往数据源库写都会报错。测试自己的连接是在写凭证文件之前按环境变量连的，不受影响。"""
        return f"PGOPTIONS=-c search_path={self.schema} -c default_transaction_read_only=on\n"

    def ok(self, cond, msg: str) -> None:
        print(("PASS " if cond else "FAIL ") + msg)
        if not cond:
            self.failed.append(msg)

    def finish(self) -> None:
        import psycopg
        with psycopg.connect(autocommit=True) as c:
            for name in self.schemas:
                c.execute(f"DROP SCHEMA {name} CASCADE")
        shutil.rmtree(self.data)
        sys.exit(1 if self.failed else 0)
