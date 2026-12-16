"""知乎视频的封面和时长，前端「影像」栏知乎视频那一格用（所有者定的：知乎视频进影像栏，点了直接去知乎）。

官方 zhihu-cli 的列表和取全文接口都不给视频封面，所以另用知乎网页的接口 `api/v4/zvideos/{号}`，按视频号一条一条取。
知乎对机房 IP 不登录的请求一律要求登录，要带所有者网页登录 cookie 里的 z_c0（所有者在后台「凭据」里填，creds.py；没填时用 凭证文件里的 ZHIHU_Z_C0）；
没有就不跑、状态说要 cookie，带了还说要登录就是 cookie 失效了（auth_invalid），要所有者在后台换一份。
视频列表用知乎任务取的 zhihu_contents（content_type = zvideo，最近一次全量列表里还在的），这里只补封面和时长，
每轮全部重取（只有十几条），一天一次。原始响应存在 raw 里，字段以后要改还能回查。
"""

import json
import re
import time
import urllib.error
import urllib.request

import creds
from common import cfg, log, now
from store import kv_get, set_status

JOB = "zhihu_video"
API = "https://www.zhihu.com/api/v4/zvideos/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
LIMIT = 4 << 20
PAUSE = 1.0
RETRY = 3600
# 还没有 cookie 时隔多久再看一眼：在后台填了会马上叫醒这个任务，这里是兜底。
SECRET_RECHECK = 600


class FetchError(Exception):
    pass


class AuthError(Exception):
    pass


class Blocked(Exception):
    """知乎的风控（不是没登录）：再接着请求只会更糟，这一轮停下。"""


class Missing(Exception):
    """视频删了或不公开了。"""


def every() -> int:
    return cfg(JOB, "every_seconds")


def _open(url: str, headers: dict) -> tuple[int, bytes]:
    """发请求，HTTP 出错也把状态码和响应体交回去，由调用方按知乎的错误码判断。"""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
            return resp.status, resp.read(LIMIT + 1)
    except urllib.error.HTTPError as e:
        return e.code, e.read(LIMIT + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"连不上（{e}）")


def fetch(token: str, z_c0: str) -> dict:
    status, data = _open(API + token, {
        "User-Agent": UA, "Accept": "application/json", "x-requested-with": "fetch",
        "Referer": f"https://www.zhihu.com/zvideo/{token}", "Cookie": f"z_c0={z_c0}",
    })
    if len(data) > LIMIT:
        raise FetchError(f"超过 {LIMIT} 字节：{token}")
    try:
        d = json.loads(data)
    except ValueError:
        raise FetchError(f"HTTP {status}，不是 JSON：{token}")
    err = d.get("error") if isinstance(d, dict) else None
    if status == 404:
        raise Missing(token)
    if isinstance(err, dict) or status != 200:
        err = err if isinstance(err, dict) else {}
        what = f"HTTP {status} code {err.get('code')}：{err.get('message') or ''}".strip()
        if err.get("need_login") or status == 401:
            raise AuthError(what)
        if status == 403:
            raise Blocked(what)
        raise FetchError(what)
    if not isinstance(d, dict):
        raise FetchError(f"响应认不出来：{token}")
    return d


def _https(url: str) -> str:
    return "https:" + url[5:] if url.startswith("http:") else url


def parse(d: dict) -> dict | None:
    """从网页接口的响应里挑出封面、画面尺寸和时长；认不出封面回 None。"""
    video = d.get("video") if isinstance(d.get("video"), dict) else {}
    cover = next((c for c in (d.get("image_url"), d.get("cover_url"), video.get("thumbnail"), d.get("thumbnail"))
                  if isinstance(c, str) and c.startswith(("http://", "https://"))), "")
    if not cover:
        return None
    try:
        duration = round(float(video.get("duration") or d.get("duration") or 0))
        width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    except (TypeError, ValueError):
        duration, width, height = 0, 0, 0
    return {"cover": _https(cover), "width": width, "height": height, "duration": duration}


def _shape(v, depth: int = 0):
    """只描述样子不带内容：字典给字段名，字符串给长度，像网址的只给主机名。认不出封面时写进日志，好照着改 parse。"""
    if isinstance(v, dict):
        return {k: _shape(x, depth + 1) for k, x in v.items()} if depth < 2 else "dict"
    if isinstance(v, list):
        return [len(v), _shape(v[0], depth + 1)] if v else [0]
    if isinstance(v, str):
        m = re.match(r"https?://([A-Za-z0-9.-]+)", v)
        return f"url:{m.group(1)}" if m else f"str({len(v)})"
    return type(v).__name__


def save(conn, vid: str, info: dict, raw: dict, fetched_at: int) -> None:
    conn.execute(
        "INSERT INTO zhihu_videos (id, cover, width, height, duration, raw, fetched_at) VALUES (%s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (id) DO UPDATE SET cover = excluded.cover, width = excluded.width, height = excluded.height,"
        " duration = excluded.duration, raw = excluded.raw, fetched_at = excluded.fetched_at",
        (vid, info["cover"], info["width"], info["height"], info["duration"], json.dumps(raw, ensure_ascii=False), fetched_at),
    )
    conn.commit()


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"zhihu_video: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    z_c0 = creds.cookies("zhihu").get("z_c0", "")
    if not z_c0:
        _report(conn, "no_secret", "还没有知乎网页的登录 cookie（z_c0）：要所有者在后台「凭据」里填")
        return SECRET_RECHECK
    listed = int(kv_get(conn, "zhihu:last_full_list_at", "0"))
    rows = conn.execute(
        "SELECT id FROM zhihu_contents WHERE content_type = 'zvideo' AND last_seen_at >= %s ORDER BY created_at DESC",
        (listed,),
    ).fetchall()
    started = now()
    got = missing = unknown = 0
    problem = ""
    for i, row in enumerate(rows):
        if i:
            time.sleep(PAUSE)
        token = row["id"].split(":", 1)[1]
        try:
            d = fetch(token, z_c0)
        except AuthError as e:
            _report(conn, "auth_invalid", f"知乎网页的登录 cookie 失效了（{e}）：要所有者重新登录知乎、把新的 z_c0 在后台「凭据」里填")
            return RETRY
        except Missing:
            missing += 1
            continue
        except Blocked as e:
            problem = f"被知乎拦了（{e}），这一轮停下"
            break
        except FetchError as e:
            problem = f"取视频 {token} 失败：{e}"
            break
        info = parse(d)
        if info is None:
            if not unknown:
                log(f"zhihu_video: 接口给的字段里没认出封面：{_shape(d)}")
            unknown += 1
            continue
        save(conn, row["id"], info, d, started)
        got += 1
    message = f"知乎视频 {len(rows)} 条，取到封面 {got} 条"
    if missing:
        message += f"，{missing} 条知乎说没有（删了或不公开）"
    if unknown:
        message += f"，{unknown} 条认不出封面（字段名写在日志里）"
    if problem or unknown:
        _report(conn, "error", "；".join(x for x in (message, problem) if x), videos=got)
        return RETRY
    _report(conn, "ok", message, videos=got)
    return None
