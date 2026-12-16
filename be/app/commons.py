"""Wikimedia Commons：所有者账号（config.json 的 commons.user）上传的图片和视频，以及现在哪些 Wikipedia 页面在用它们。前端「影像」栏用（所有者 2026-12-06 要的，仅供海外）。

数据都来自 Commons 的公开接口，不用登录、不用令牌：
- 上传的文件：`list=allimages&aiuser=…`，一页 500 条翻到完；
- 每个文件的缩略图地址（图片、视频都给一张静态图）和使用情况：`prop=imageinfo|globalusage`，50 个文件一批。globalusage 是 Commons 记的「哪些 Wikimedia 页面嵌用了它」，
  只留 `*.wikipedia.org` 的条目页（ns 0）；现在没有页面在用的（页面后来改版不再用了）不列，所有者说就算了；
- **视频（webm）有个例外**：页面里常常不是嵌入而是用外部链接指向 Commons 的文件页（比如信息框的说明里写 `[https://commons.wikimedia.org/wiki/File:xxx.webm 航拍影像]`），
  globalusage 记不到。所以 globalusage 没有记录的视频，再到 config.json 的 commons.search_wikis 列的各语言版本里按文件名全文搜（只搜跟这些文件内容相关的几个：中、英、日、马来、越南、印尼、泰文版；全搜太慢，一个版本每个视频要两次搜索加核对）（`insource:"文件名"`，
  文件名里的空格写成下划线的也搜一遍），搜到的页面再逐个核对（渲染出来的 HTML 里有嵌入这个文件、或有指向它的文件页、或直接指向它的媒体地址的链接）才算数；搜过的一周内（commons.search_days）不重搜。
  图片没有 globalusage 记录就是真的没在页面里（所有者说的），不搜。
缩略图（commons.thumb_width 宽）下载下来存着，页面经本站的图片代理取；只给还有页面在用的文件下载。
每轮把上传列表翻到尾，列表有一页没拿到就整轮作废；没了的（删了、不是这个账号上传的了）靠 last_seen_at 判断，不删行。
"""

import calendar
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from common import cfg, log, now, user_agent
from store import kv_set, set_status

JOB = "commons"
API = "https://commons.wikimedia.org/w/api.php"
WIKI_API = "https://{host}/w/api.php"
LIMIT = 8 << 20
MAX_IMAGE = 10 << 20
PAUSE = 0.5
SEARCH_PAUSE = 1.2
RETRY = 3600
BATCH = 50


class FetchError(Exception):
    pass


def every() -> int:
    return cfg(JOB, "every_seconds")


def _get(api: str, **params) -> dict:
    """GET 一个 MediaWiki 接口；被限流（429）就按它说的等一等再试，三次还不行算失败。"""
    params.update(format="json", formatversion="2")
    url = api + "?" + urllib.parse.urlencode(params)
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": user_agent(), "Accept": "application/json"}), timeout=60) as resp:
                data = resp.read(LIMIT + 1)
            break
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:
                try:
                    wait = int(e.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                time.sleep(min(60, wait or 10 * attempt))
                continue
            raise FetchError(f"HTTP {e.code}：{urllib.parse.urlsplit(api).netloc}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise FetchError(f"连不上：{urllib.parse.urlsplit(api).netloc}（{getattr(e, 'reason', None) or e}）")
    if len(data) > LIMIT:
        raise FetchError("响应太大")
    try:
        d = json.loads(data)
    except ValueError as e:
        raise FetchError(f"不是 JSON：{e}")
    if not isinstance(d, dict):
        raise FetchError("响应不是对象")
    if d.get("error"):
        raise FetchError(f"接口报错：{d['error'].get('code')}")
    return d


def _unix(iso: str | None) -> int:
    try:
        return calendar.timegm(time.strptime((iso or "")[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def _query(api: str, **params) -> list[dict]:
    """把一个 action=query 翻到尾，每一轮的 query 部分按顺序给出来。"""
    out, cont = [], {}
    while True:
        d = _get(api, action="query", **params, **cont)
        out.append(d.get("query") or {})
        if "continue" not in d:
            return out
        cont = d["continue"]
        time.sleep(PAUSE)


def list_uploads(user: str) -> list[str]:
    """这个账号上传的文件名（不带 File: 前缀），上传时间新到旧。"""
    names: list[str] = []
    for q in _query(API, list="allimages", aisort="timestamp", aidir="descending", aiuser=user, ailimit="500", aiprop="timestamp"):
        names += [str(i["name"]) for i in q.get("allimages") or []]
    return names


def _wikipedia_usage(items: list[dict]) -> list[dict]:
    """globalusage 里只留 Wikipedia 的条目页：[{wiki: 域名, title, url}]。"""
    out, seen = [], set()
    for g in items:
        host = str(g.get("wiki") or "")
        if not host.endswith(".wikipedia.org") or int(g.get("ns") or 0) != 0:
            continue
        key = (host, g.get("title"))
        if key in seen:
            continue
        seen.add(key)
        out.append({"wiki": host, "title": str(g["title"]), "url": str(g["url"])})
    return out


def fetch_info(names: list[str], thumb_width: int) -> list[dict]:
    """每个文件：页面号、文件名、类型、缩略图、上传时间、Wikipedia 上的使用情况。没了的（missing）不给。"""
    out: list[dict] = []
    for k in range(0, len(names), BATCH):
        pages: dict[int, dict] = {}
        for q in _query(API, titles="|".join("File:" + n for n in names[k:k + BATCH]), prop="imageinfo|globalusage",
                        iiprop="url|size|mime|timestamp", iiurlwidth=str(thumb_width), gulimit="500", guprop="url|namespace"):
            for p in q.get("pages") or []:
                if p.get("missing"):
                    continue
                # 翻页续传的回应里，同一个文件可能只带下一批 globalusage、不再带 imageinfo：按页面号合在一起。
                cur = pages.setdefault(int(p["pageid"]), {"info": None, "title": p["title"], "usage": []})
                if p.get("imageinfo"):
                    cur["info"] = p["imageinfo"][0]
                cur["usage"] += p.get("globalusage") or []
        for pid, p in pages.items():
            ii = p["info"]
            if not ii:
                continue
            mime = str(ii.get("mime") or "")
            out.append({
                "id": pid, "name": p["title"].split(":", 1)[1].replace(" ", "_") if ":" in p["title"] else p["title"],
                "mime": mime, "media": "video" if mime.startswith("video/") else "image",
                "uploaded_at": _unix(ii.get("timestamp")), "thumb_src": str(ii.get("thumburl") or ""),
                "width": int(ii.get("thumbwidth") or 0) or None, "height": int(ii.get("thumbheight") or 0) or None,
                "usage": _wikipedia_usage(p["usage"]),
            })
        time.sleep(PAUSE)
    return out


def display_title(name: str) -> str:
    """文件名当标题：去掉扩展名，下划线换成空格。"""
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return stem.replace("_", " ").strip()


def _page_url(host: str, title: str) -> str:
    return f"https://{host}/wiki/{urllib.parse.quote(title.replace(' ', '_'), safe='/:(),')}"


def _references(host: str, title: str, name: str) -> bool:
    """这个页面渲染出来的结果里真有这个文件：嵌入的图片或视频，或者指向它的文件页、直接指向它的媒体地址的链接（只搜到文字、其实在注释里的不算）。
    看渲染出来的 HTML 里的链接，不看解析接口的 externallinks：信息框说明这类经模板生成的外链它不记（麻坡页的航拍影像就是这样）。"""
    d = _get(WIKI_API.format(host=host), action="parse", page=title, prop="text|images", redirects="1")
    p = d.get("parse") or {}
    want = name.replace("_", " ").lower()
    if any(str(i).replace("_", " ").lower() == want for i in p.get("images") or []):
        return True
    for href in re.findall(r'href="([^"]*)"', str(p.get("text") or "")):
        u = urllib.parse.unquote(html.unescape(href)).split("#")[0].split("?")[0].replace("_", " ").lower().rstrip("/")
        # 指向文件页（…/File:名字），或直接指向媒体文件本身（upload.wikimedia.org/wikipedia/commons/x/xx/名字，顺化皇城页的航拍视频就是这样）。
        if u.endswith("file:" + want) and (u.startswith("/wiki/") or "commons.wikimedia.org" in u):
            return True
        if u.endswith("/" + want) and ("upload.wikimedia.org" in u or "commons.wikimedia.org" in u):
            return True
    return False


def search_linked(name: str, wikis: list[str]) -> list[dict]:
    """globalusage 记不到的视频：到这些语言版本（"zh"、"en"…）里按文件名全文搜，搜到的页面核对过才算。有一个版本搜不了（FetchError）整个往上抛。"""
    forms = list(dict.fromkeys([name.replace("_", " "), name]))
    found, seen = [], set()
    for lang in wikis:
        host = f"{lang}.wikipedia.org"
        for form in forms:
            d = _get(WIKI_API.format(host=host), action="query", list="search", srsearch=f'insource:"{form}"', srnamespace="0", srlimit="10", srprop="")
            for hit in (d.get("query") or {}).get("search") or []:
                title = str(hit["title"])
                if (host, title) in seen:
                    continue
                time.sleep(SEARCH_PAUSE)
                if _references(host, title, name):
                    seen.add((host, title))
                    found.append({"wiki": host, "title": title, "url": _page_url(host, title)})
            time.sleep(SEARCH_PAUSE)
    return found


def download(url: str) -> tuple[bytes, str]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": user_agent()}), timeout=60) as resp:
            data = resp.read(MAX_IMAGE + 1)
            mime = (resp.headers.get_content_type() or "").lower()
    except urllib.error.HTTPError as e:
        raise FetchError(f"图 HTTP {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"图连不上（{getattr(e, 'reason', e)}）")
    if len(data) > MAX_IMAGE:
        raise FetchError(f"图超过 {MAX_IMAGE} 字节")
    if not mime.startswith("image/"):
        raise FetchError(f"缩略图不是图片：{mime}")
    return data, mime


def save_file(conn, f: dict, linked: list[dict], checked: int | None, seen_at: int) -> None:
    conn.execute(
        "INSERT INTO commons_files (id, name, title, media, mime, width, height, uploaded_at, usage, linked, linked_checked_at, thumb_src, first_seen_at, last_seen_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (id) DO UPDATE SET name = excluded.name, title = excluded.title, media = excluded.media, mime = excluded.mime,"
        " width = excluded.width, height = excluded.height, uploaded_at = excluded.uploaded_at, usage = excluded.usage, linked = excluded.linked,"
        " linked_checked_at = excluded.linked_checked_at, thumb_src = excluded.thumb_src, last_seen_at = excluded.last_seen_at",
        (f["id"], f["name"], display_title(f["name"]), f["media"], f["mime"], f["width"], f["height"], f["uploaded_at"],
         json.dumps(f["usage"], ensure_ascii=False), json.dumps(linked, ensure_ascii=False), checked, f["thumb_src"], seen_at, seen_at))


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"commons: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    user = str(cfg(JOB, "user") or "").strip()
    if not user:
        _report(conn, "error", "还不知道取哪个账号的上传：填 config.json 的 commons.user")
        return RETRY
    thumb_width = int(cfg(JOB, "thumb_width"))
    wikis = [str(w) for w in cfg(JOB, "search_wikis")]
    recheck = int(cfg(JOB, "search_days")) * 86400
    started = now()
    try:
        files = fetch_info(list_uploads(user), thumb_width)
    except FetchError as e:
        _report(conn, "error", f"取上传列表失败：{e}")
        return RETRY
    old = {r["id"]: r for r in conn.execute("SELECT id, linked, linked_checked_at FROM commons_files").fetchall()}
    notes: list[str] = []
    for f in files:
        prev = old.get(f["id"])
        linked, checked = (prev["linked"], prev["linked_checked_at"]) if prev else ([], None)
        if f["media"] == "video" and not f["usage"] and (checked is None or started - checked >= recheck):
            try:
                linked, checked = search_linked(f["name"], wikis), started
            except FetchError as e:
                notes.append(f"{f['name']} 的页面没搜成（{e}）")
        save_file(conn, f, linked, checked, started)
    conn.commit()
    kv_set(conn, "commons:last_full_list_at", started)

    # 只给还有页面在用的文件下载缩略图（还没有、或者图床上的地址变了的才下）。
    got = 0
    todo = conn.execute(
        "SELECT id, name, thumb_src FROM commons_files WHERE last_seen_at = %s AND thumb_src <> '' AND (jsonb_array_length(usage) > 0 OR jsonb_array_length(linked) > 0)"
        " AND (thumb IS NULL OR thumb_from IS DISTINCT FROM thumb_src) ORDER BY uploaded_at DESC", (started,)).fetchall()
    for r in todo:
        try:
            data, mime = download(r["thumb_src"])
        except FetchError as e:
            notes.append(f"{r['name']} 的缩略图没下成（{e}）")
            continue
        conn.execute("UPDATE commons_files SET thumb = %s, thumb_mime = %s, thumb_from = %s, fetched_at = %s WHERE id = %s",
                     (data, mime, r["thumb_src"], now(), r["id"]))
        conn.commit()
        got += 1
        time.sleep(PAUSE)
    used = conn.execute("SELECT count(*) AS n FROM commons_files WHERE last_seen_at = %s AND (jsonb_array_length(usage) > 0 OR jsonb_array_length(linked) > 0)",
                        (started,)).fetchone()["n"]
    msg = f"{user} 上传的 {len(files)} 个文件，{used} 个有页面在用，新下了 {got} 张缩略图"
    if notes:
        _report(conn, "error", f"{msg}；{len(notes)} 处没成，如 {notes[0]}", files=len(files), used=used)
        return RETRY
    _report(conn, "ok", msg, files=len(files), used=used)
    return None
