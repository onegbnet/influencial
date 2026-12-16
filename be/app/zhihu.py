"""知乎：用官方 zhihu-cli 读 Access Secret 所属账号自己的创作。

每轮先把创作列表从头翻到尾（列表额度每天一万次，翻全量也够用），这样计数会刷新、
新条目和删掉的条目都能发现；再给还没有全文的条目取全文。全文与评论、统计共用每天
200 次的额度（未实名账号只有 10 次），所以每天只用其中一部分，给所有者自己留余量。
"""

import hashlib
import io
import json
import os
import platform
import re
import subprocess
import tarfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import creds
from common import DATA, beijing_day, cfg, log, now
from store import kv_get, kv_set, set_status

JOB = "zhihu"
# 没凭证或凭证失效时不调接口，只是隔一会儿看看凭证文件换了没有。
SECRET_RECHECK = 600

MANIFEST_URL = "https://developer-cdn.zhihu.com/zhihu-cli/releases/stable/manifest.json"
MANIFEST_HOST = "developer-cdn.zhihu.com"
# 官方文档包 0.7.3 要求的最低版本。已装的版本够用就不动它，要升级就改这里。
MIN_VERSION = (0, 6, 1)
CLI_PATH = DATA / "bin" / "zhihu-cli"
# CLI 在 HOME 下放自己的配置；容器里没有桌面密钥链，凭证只经环境变量交给它。
CLI_HOME = DATA / "zhihu-cli-home"

PAGE_LIMIT = 50
MAX_PAGES = 2000
# 出口和所有者家里上网共用，请求之间停一下，免得触发限流连累所有者自己。
PAUSE = 1.0
# me content 不支持问题。
BODY_TYPES = ("answer", "article", "pin", "zvideo")


class CliError(Exception):
    """zhihu-cli 非零退出。exit_code 沿用 CLI 的约定：3 鉴权，4 额度或限流，5 网络，6 服务端。"""

    def __init__(self, exit_code: int, summary: str):
        super().__init__(f"exit {exit_code}: {summary}")
        self.exit_code = exit_code
        self.summary = summary


def _version_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("-")[0].split(".")[:3])


def _cli_version(path: Path) -> str | None:
    try:
        r = subprocess.run([str(path), "version"], capture_output=True, text=True, timeout=20)
    except OSError:
        return None
    m = re.search(r'"version"\s*:\s*"([^"]+)"', r.stdout)
    return m.group(1) if m else None


def _check_host(resp) -> None:
    if urlparse(resp.geturl()).hostname != MANIFEST_HOST:
        raise RuntimeError(f"下载被跳转到了别的主机：{resp.geturl()}")


def _fetch(url: str, max_bytes: int) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as resp:
        _check_host(resp)
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise RuntimeError(f"{url} 超过 {max_bytes} 字节")
    return data


class DownloadPending(Exception):
    """归档还没下完。已下的部分留在数据卷里，下一轮接着下。"""


def _download_resumable(url: str, size: int, part: Path) -> None:
    """断点续传下载到 part。从新加坡出口到知乎 CDN 只有每秒几 KB，一次下不完是常态。"""
    # 一轮里最多花这么久，没下完就先让出来，下一轮接着下。
    deadline = time.monotonic() + cfg(JOB, "download_budget_seconds")
    while time.monotonic() < deadline:
        have = part.stat().st_size if part.exists() else 0
        if have > size:
            part.unlink()
            continue
        if have == size:
            return
        req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                _check_host(resp)
                # 服务端不认 Range、回了整个文件时从头写。
                with open(part, "ab" if resp.status == 206 else "wb") as f:
                    while time.monotonic() < deadline:
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
        except OSError:
            pass
        if (part.stat().st_size if part.exists() else 0) <= have:
            time.sleep(5)
    have = part.stat().st_size if part.exists() else 0
    if have != size:
        raise DownloadPending(f"zhihu-cli 下载中：{have}/{size} 字节")


def _platform() -> str:
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "linux-amd64"
    if m in ("aarch64", "arm64"):
        return "linux-arm64"
    raise RuntimeError(f"zhihu-cli 不支持这个架构：{m}")


def ensure_cli() -> Path:
    """按官方 manifest 下载并校验 zhihu-cli，做法照官方 setup.sh：核主机、大小、sha256、归档结构和自报版本。"""
    v = _cli_version(CLI_PATH) if CLI_PATH.exists() else None
    if v and _version_tuple(v) >= MIN_VERSION:
        return CLI_PATH

    manifest = json.loads(_fetch(MANIFEST_URL, 1 << 20))
    latest = manifest["cli"]["latest_version"]
    art = manifest["cli"]["artifacts"][_platform()]
    if urlparse(art["url"]).scheme != "https" or urlparse(art["url"]).hostname != MANIFEST_HOST:
        raise RuntimeError(f"manifest 里的下载地址不在官方主机上：{art['url']}")
    CLI_PATH.parent.mkdir(parents=True, exist_ok=True)
    part = CLI_PATH.with_name(f".zhihu-cli-{latest}-{art['sha256'][:12]}.tgz.part")
    _download_resumable(art["url"], int(art["size"]), part)
    blob = part.read_bytes()
    if hashlib.sha256(blob).hexdigest() != art["sha256"]:
        part.unlink()
        raise RuntimeError("zhihu-cli 归档 sha256 和 manifest 不符，已删掉重下")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        if tf.getnames() != ["zhihu-cli"] or not tf.getmember("zhihu-cli").isfile():
            raise RuntimeError("zhihu-cli 归档结构不对")
        binary = tf.extractfile("zhihu-cli").read()

    tmp = CLI_PATH.with_name(".zhihu-cli.new")
    tmp.write_bytes(binary)
    tmp.chmod(0o755)
    got = _cli_version(tmp)
    if got != latest:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"下载的 zhihu-cli 自报版本 {got}，manifest 写的是 {latest}")
    os.replace(tmp, CLI_PATH)
    part.unlink()
    log(f"zhihu: 已安装 zhihu-cli {latest}")
    return CLI_PATH


def _error_summary(stdout: str, stderr: str) -> str:
    try:
        out = json.loads(stdout)
    except ValueError:
        out = None
    if isinstance(out, dict):
        err = out.get("error")
        if isinstance(err, dict):
            return f"{err.get('code', '')} {err.get('message', '')}".strip()
        if "Code" in out:
            return f"Code={out.get('Code')} {out.get('Message', '')}".strip()
    first = (stderr.strip().splitlines() or [""])[0]
    return first[:300]


def run_cli(secret: str, *args: str, timeout: int = 60) -> dict:
    """跑一条 zhihu-cli 命令，返回解析后的 JSON。只记错误摘要，不记返回的内容。"""
    CLI_HOME.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(CLI_HOME),
        "ZHIHU_ACCESS_SECRET": secret,
    }
    try:
        r = subprocess.run([str(CLI_PATH), *args], env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CliError(5, f"{args[0]} {args[1] if len(args) > 1 else ''} 超时".strip())
    if r.returncode != 0:
        raise CliError(r.returncode, _error_summary(r.stdout, r.stderr))
    data = json.loads(r.stdout)
    # 退出码为 0 时理应 Code=0；不是的话按服务端错误处理，不当成空结果。
    if isinstance(data, dict) and data.get("Code", 0) != 0:
        raise CliError(6, _error_summary(r.stdout, ""))
    return data


def content_id(content_type: str, url: str) -> str:
    """条目的稳定 id："<类型>:<链接最后一段>"。同一条回答可能有 /answer/1 和 /question/2/answer/1 两种链接。"""
    return f"{content_type}:{urlparse(url).path.rstrip('/').rsplit('/', 1)[-1]}"


def crawl_list(conn, secret: str) -> int:
    offset = 0
    seen = 0
    for _ in range(MAX_PAGES):
        data = run_cli(secret, "me", "contents", "--type", "all", "--sort", "ts", "--order", "desc",
                       "--offset", str(offset), "--limit", str(PAGE_LIMIT))
        d = data.get("Data") or {}
        t = now()
        for it in d.get("Items") or []:
            conn.execute(
                """INSERT INTO zhihu_contents
                     (id, url, content_type, title, summary, created_at, like_count, comment_count,
                      favorite_count, first_seen_at, last_seen_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET
                     url = excluded.url, content_type = excluded.content_type, title = excluded.title,
                     summary = excluded.summary, created_at = excluded.created_at,
                     like_count = excluded.like_count, comment_count = excluded.comment_count,
                     favorite_count = excluded.favorite_count, last_seen_at = excluded.last_seen_at""",
                (content_id(it["ContentType"], it["Url"]), it["Url"], it["ContentType"],
                 it.get("Title", ""), it.get("Summary", ""),
                 int(it.get("CreatedAt", 0)), int(it.get("LikeCount", 0)), int(it.get("CommentCount", 0)),
                 int(it.get("FavoriteCount", 0)), t, t),
            )
            seen += 1
        conn.commit()

        paging = d.get("Paging")
        if not isinstance(paging, dict) or "IsEnd" not in paging:
            raise CliError(6, "列表响应里没有分页信息")
        if paging["IsEnd"]:
            return seen
        # 按服务端给的 NextOffset 翻页，不按条数推算；缺失或不递增就停，免得原地打转。
        try:
            nxt = int(paging.get("NextOffset"))
        except (TypeError, ValueError):
            raise CliError(6, "IsEnd=false 但没有 NextOffset")
        if nxt <= offset:
            raise CliError(6, f"NextOffset 不递增：{offset} → {nxt}")
        offset = nxt
        time.sleep(PAUSE)
    raise CliError(6, f"翻了 {MAX_PAGES} 页还没到底")


def fetch_bodies(conn, secret: str, listed_since: int) -> tuple[int, str]:
    """给还没有全文的条目取全文，返回取到几篇和一句附注。只有鉴权失败会抛出来。"""
    day = beijing_day()
    if kv_get(conn, "zhihu:body_day") != day:
        kv_set(conn, "zhihu:body_day", day)
        kv_set(conn, "zhihu:body_used", 0)
    daily = cfg(JOB, "body_daily")
    used = int(kv_get(conn, "zhihu:body_used", "0"))
    if used >= daily:
        return 0, ""

    rows = conn.execute(
        """SELECT id, url FROM zhihu_contents
           WHERE body IS NULL AND body_error IS NULL AND content_type = ANY(%s) AND last_seen_at >= %s
           ORDER BY created_at DESC LIMIT %s""",
        (list(BODY_TYPES), listed_since, daily - used),
    ).fetchall()
    got = 0
    for row in rows:
        # 不知道失败的调用算不算额度，一律按用掉算，宁可少取。
        used += 1
        kv_set(conn, "zhihu:body_used", used)
        try:
            data = run_cli(secret, "me", "content", "--content-url", row["url"])
        except CliError as e:
            # 参数错误（内容不可用、非本人）重试也不会好，记下来以后跳过。
            if e.exit_code == 2 or "Code=10001" in e.summary:
                conn.execute("UPDATE zhihu_contents SET body_error = %s WHERE id = %s", (e.summary, row["id"]))
                conn.commit()
                continue
            if e.exit_code == 3:
                raise
            if e.exit_code == 4:
                kv_set(conn, "zhihu:body_used", daily)
                return got, "；全文今天的额度用完了"
            return got, f"；取全文失败：{e}"
        d = data.get("Data") or {}
        conn.execute(
            "UPDATE zhihu_contents SET body = %s, body_fetched_at = %s WHERE id = %s",
            (d.get("Body", ""), now(), row["id"]),
        )
        conn.commit()
        got += 1
        time.sleep(PAUSE)
    return got, ""


_last_state = None
_bad_secret = None  # 失效凭证的指纹，只在内存里用来判断凭证文件换没换


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"zhihu: [{state}] {message}")
        _last_state = (state, message)


def every() -> int:
    return cfg(JOB, "every_seconds")


def run(conn) -> int | None:
    """跑一轮。按常规间隔再跑就返回 None；要另定重试时间就返回多少秒后再跑。"""
    global _bad_secret
    try:
        ensure_cli()
    except DownloadPending as e:
        _report(conn, "error", str(e))
        return 60
    except Exception as e:
        _report(conn, "error", f"安装 zhihu-cli 失败：{e}")
        return 3600

    secret = creds.get("ZHIHU_ACCESS_SECRET")
    if not secret:
        _report(conn, "no_secret", "还没有知乎 Access Secret：要所有者在后台「凭据」里填")
        return SECRET_RECHECK
    fp = hashlib.sha256(secret.encode()).hexdigest()
    if fp == _bad_secret:
        return SECRET_RECHECK

    def auth_invalid(e: CliError) -> int:
        global _bad_secret
        _bad_secret = fp
        _report(conn, "auth_invalid", f"Access Secret 无效（{e.summary}）：要所有者在 developer.zhihu.com/profile 重新申请、在后台「凭据」里填")
        return SECRET_RECHECK

    started = now()
    try:
        n = crawl_list(conn, secret)
    except CliError as e:
        if e.exit_code == 3:
            return auth_invalid(e)
        if e.exit_code == 4:
            _report(conn, "quota", f"列表被限流或额度用完：{e.summary}")
            return None
        _report(conn, "error", f"取列表失败：{e}")
        return 1800
    kv_set(conn, "zhihu:last_full_list_at", started)

    try:
        b, note = fetch_bodies(conn, secret, started)
    except CliError as e:
        return auth_invalid(e)

    pending = conn.execute(
        "SELECT COUNT(*) AS n FROM zhihu_contents WHERE body IS NULL AND body_error IS NULL "
        "AND content_type = ANY(%s) AND last_seen_at >= %s",
        (list(BODY_TYPES), started),
    ).fetchone()["n"]
    _report(conn, "ok", f"列表 {n} 条，本轮取全文 {b} 篇，还差 {pending} 篇{note}", items=n, bodies_pending=pending)
    return None
