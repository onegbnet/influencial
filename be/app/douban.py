"""豆瓣：所有者人物页（personage）上关联的图书作品，前端「作品」栏用。

全部作品列在人物页的「全部作品」网页上（每页 10 部，按出版时间新到旧），这个网页要登录：带所有者豆瓣网页登录的 cookie
（dbcl2，所有者在后台「凭据」里填，见 creds.py；保活见 douban_login.py）一页页翻完。没登录的请求豆瓣会转去 sec.douban.com 的 JS 验证。
没有登录 cookie、或者登录没过的时候，退回人物页上取数的 JSON 接口：它们不用登录，但只给前 10 部、不认翻页参数，
所以取三份「前 10」——按出版时间、按收藏数、按热度——按条目号合起来；合起来不到豆瓣报的总数，就是作品多到凑不齐了，见 run。
作品一年才一两部，取得很稀（config.json 的 douban.every_seconds）。

每部作品的详细信息（副标题、作者、译者、出版社、出版时间、页数、简介）另从单本书的接口取，作品栏的「代表作品」模式要用；
跟作品列表一样很少变，一个常规间隔才重取一次。

人物页的「图片」（人物图库，`/personage/{pid}/photos/`，现在 10 张）也每次抓一遍：后台「作品」Tab 给代表作品配图时从里面选（所有者 2026-11-25 要的）。
列表页一张一个 `<li data-id>`，带原图尺寸和说明（页面上被截断过）；完整的标题（所有者在图库里给这张图填的，首页配图的题注用它）要到每张图的详情页取，每轮取一遍（现在 10 张）；图下载 l 档（约 1600 宽）和 m 档（540 宽，后台缩略图用）各存一份，图库网页要登录，
用同一份登录 cookie；取不到图库不影响作品列表（状态里写明），没了的图靠 last_seen_at 判断。

封面在豆瓣图床上，图床只认豆瓣自己的来源页（不带 Referer 回 418，别的站回 403），访客的浏览器拿不到；
所以每张封面在这里下载一次、存进 PG，前端经 API 取了放边缘缓存，访客看图不碰豆瓣。
豆瓣换了封面，图床上的文件名会变，下一轮就重新下载。
"""

import html
import http.client
import json
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request

import creds
from common import cfg, log, now, user_agent
from store import kv_get, kv_set, set_status

JOB = "douban"
SESSION = "douban"
# 「全部作品」网页，参数照网页上翻页链接的写法；start 是从第几部起（每页 10 部）。
CREATIONS_URL = "https://www.douban.com/personage/{pid}/creations?type=writer&start={start}&sortby=time&role=&format=pic"
CREATIONS_REFERER = "https://www.douban.com/personage/{pid}/"
# 翻页的上限，防着页面出错时一直翻下去（现在 13 部、两页）。
MAX_PAGES = 30
CREATIONS_TOTAL = re.compile(r"<title>[^<]*全部作品\s*\((\d+)\)")
CREATION = re.compile(r'<li class="creation">(.*?)</li>', re.S)
CREATION_BOOK = re.compile(r'href="(https://book\.douban\.com/subject/(\d+)/)"')
CREATION_TITLE = re.compile(r"<h6>\s*<a [^>]*>(.*?)</a>", re.S)
CREATION_YEAR = re.compile(r"</a>\s*<span>\((\d{4})?[^)<]*\)</span>")
CREATION_ROLES = re.compile(r"<span>\s*\[(.*?)\]\s*</span>", re.S)
CREATION_COVER = re.compile(r'<img src="([^"]+)"')
# 人物页作品区用的接口，title=图书 只要书；sortby 是 time（出版时间新到旧）或 collection（收藏数多到少）。
# count 写多少都只给 10 部。
WORKS_URL = "https://www.douban.com/j/personage/{pid}/works?title=%E5%9B%BE%E4%B9%A6&sortby={sortby}&count=100"
# 人物页的基本信息接口，其中 work_collections 模块按热度给前 10 部，带出版年份和所有者在每部书里的角色（译者、编者……）。
REXXAR_URL = "https://m.douban.com/rexxar/api/v2/elessar/subject/{pid}"
REXXAR_REFERER = "https://www.douban.com/personage/{pid}/"
COVER_REFERER = "https://book.douban.com/"
# 人物图库（「图片」）：列表页每页若干张，start 是从第几张起；sortby=time 按时间。
PHOTOS_URL = "https://www.douban.com/personage/{pid}/photos/?start={start}&sortby=time&size=a&subtype=a"
PHOTOS_REFERER = "https://www.douban.com/personage/{pid}/"
PHOTO_ITEM = re.compile(r'<li data-id="(\d+)">(.*?)</li>', re.S)
PHOTO_FILE = re.compile(r'/view/photo/photo/public/(p\d+\.jpg)')
PHOTO_SIZE = re.compile(r'<div class="size">\s*(\d+)\s*x\s*(\d+)\s*</div>')
PHOTO_NAME = re.compile(r'<div class="name">\s*(.*?)\s*</div>', re.S)
# 图的详情页：完整的标题（所有者填的说明）在 photo_descri 里的 edtext。
PHOTO_PAGE_URL = "https://www.douban.com/personage/{pid}/photo/{id}/"
PHOTO_TITLE = re.compile(r'<div class="photo_descri">\s*<div class="edtext[^"]*">(.*?)</div>', re.S)
# 图库图片的两档：l（约 1600 宽，配图用）、m（540 宽，后台缩略图用）。图床跟封面一样只认豆瓣自己的来源页。
PHOTO_IMAGE_URL = "https://img2.doubanio.com/view/photo/{size}/public/{file}"
PHOTO_IMAGE_REFERER = "https://www.douban.com/"
MAX_PHOTO_PAGES = 40
MAX_PHOTO_BYTES = 8 << 20
# 单本书的接口（移动版网页取数用的），要带 m.douban.com 的来源页。
BOOK_URL = "https://m.douban.com/rexxar/api/v2/book/{id}"
BOOK_REFERER = "https://m.douban.com/"
# 从单本书的接口里存下来的字段，原样存（豆瓣给的大多是列表，比如几个作者、几个出版社）。
DETAIL_KEYS = ("subtitle", "author", "translator", "press", "pubdate", "pages", "intro")
# 图床上的 m 尺寸宽 540，卡片 9rem 宽，高清屏上也够；l 尺寸要大三倍。
COVER_URL = "https://img2.doubanio.com/view/subject/m/public/{file}"
COVER_FILE = re.compile(r"/view/subject/[a-z]+/public/(s\d+\.jpg)$")
MAX_COVER_BYTES = 2 << 20
# 封面一张张下，中间停一下。
PAUSE = 1.0
# 取不到时隔多久再试，不等常规间隔。
RETRY = 3600
# 到豆瓣偶尔 TLS 握手超时，过一会儿再连常常就好了：连不上的请求停这么久再试一次。
RECONNECT_PAUSE = 3


class FetchError(Exception):
    pass


class NoCreations(FetchError):
    """「全部作品」网页取不到：没登录上（豆瓣把请求转走了），或者页面认不出来。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_no_redirect = urllib.request.build_opener(_NoRedirect)


def _get(url: str, referer: str | None = None, limit: int = 1 << 20, cookies: dict | None = None) -> bytes:
    """取一个地址。带 cookies 的是要登录的网页：不跟跳转，被转走就是没登录上（NoCreations）。"""
    headers = {"User-Agent": user_agent()}
    if referer:
        headers["Referer"] = referer
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    for attempt in range(2):
        try:
            opener = _no_redirect.open if cookies else urllib.request.urlopen
            with opener(urllib.request.Request(url, headers=headers), timeout=30) as resp:
                data = resp.read(limit + 1)
            break
        except urllib.error.HTTPError as e:
            if cookies and 300 <= e.code < 400:
                host = urllib.parse.urlsplit(e.headers.get("Location") or "").hostname
                raise NoCreations(f"豆瓣把请求转去了 {host or '别处'}，多半是没登录上")
            raise FetchError(f"HTTP {e.code}：{url}")
        # 豆瓣偶尔 TLS 握手超时，也偶尔响应体传到一半断掉（IncompleteRead），都是停一下再连一次。
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
            if attempt:
                raise FetchError(f"连不上：{url}（{e}）")
            time.sleep(RECONNECT_PAUSE)
    if len(data) > limit:
        raise FetchError(f"超过 {limit} 字节：{url}")
    return data


def _works_list(pid: str, sortby: str) -> tuple[list[dict], int]:
    try:
        d = json.loads(_get(WORKS_URL.format(pid=pid, sortby=sortby)))
        if d.get("r") != 0:
            raise FetchError(f"作品接口（{sortby}）报错：r={d.get('r')}")
        return [it["subject"] for it in d["data"]["items"]], int(d["data"]["total"])
    except (ValueError, KeyError, TypeError) as e:
        raise FetchError(f"作品接口（{sortby}）的响应认不出来：{e!r}")


def _hot_list(pid: str) -> tuple[list[dict], int]:
    """基本信息接口里按热度的前 10 部，字段换成跟作品接口一样的名字。人物页上没有图书就是空的。"""
    try:
        d = json.loads(_get(REXXAR_URL.format(pid=pid), referer=REXXAR_REFERER.format(pid=pid)))
        for m in d.get("modules") or []:
            if m.get("type") != "work_collections":
                continue
            for c in m["payload"]["collections"]:
                if c.get("title") != "图书":
                    continue
                works = [{
                    "id": w["subject"]["id"],
                    "title": w["subject"]["title"],
                    "url": w["subject"]["url"],
                    "year": ((w["subject"].get("extra") or {}).get("year") or ""),
                    "cover_url": (((w["subject"].get("cover") or {}).get("normal") or {}).get("url") or ""),
                    "roles": w.get("roles") or [],
                } for w in c["works"]]
                return works, int(c["total"])
        return [], 0
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise FetchError(f"人物基本信息接口的响应认不出来：{e!r}")


def parse_creations(page: str) -> tuple[list[dict], int, int]:
    """「全部作品」网页的一页：这一页上的图书作品（字段名跟作品接口一样）、这一页一共几条（含不是书的）、豆瓣报的作品总数。"""
    m = CREATIONS_TOTAL.search(page)
    if not m:
        raise NoCreations("页面上没有「全部作品 (N)」，认不出来")
    items = CREATION.findall(page)
    works = []
    for it in items:
        book = CREATION_BOOK.search(it)
        if not book:
            continue
        title = CREATION_TITLE.search(it)
        if not title or not html.unescape(title.group(1)).strip():
            raise NoCreations(f"认不出条目 {book.group(2)} 的书名")
        year, roles, cover = CREATION_YEAR.search(it), CREATION_ROLES.search(it), CREATION_COVER.search(it)
        works.append({
            "id": book.group(2),
            "title": html.unescape(title.group(1)).strip(),
            "url": book.group(1),
            "year": (year.group(1) or "") if year else "",
            "cover_url": html.unescape(cover.group(1)) if cover else "",
            "roles": [r.strip() for r in html.unescape(roles.group(1)).split("/") if r.strip()] if roles else [],
        })
    return works, len(items), int(m.group(1))


def fetch_creations(pid: str, cookies: dict) -> tuple[list[dict], int]:
    """带登录一页页翻完「全部作品」网页，返回其中的图书作品（豆瓣排的出版时间新到旧）和图书的总数。
    作品里要是有不是书的（电影之类），翻完了就从总数里减掉，不然永远凑不齐；没翻完照豆瓣报的总数，run 会当成凑不齐。"""
    works: dict[str, dict] = {}
    seen, total, start = 0, 0, 0
    for _ in range(MAX_PAGES):
        page = _get(CREATIONS_URL.format(pid=pid, start=start), referer=CREATIONS_REFERER.format(pid=pid), cookies=cookies)
        got, n, total = parse_creations(page.decode("utf-8", "replace"))
        for w in got:
            works.setdefault(w["id"], w)
        seen += n
        if not n or seen >= total:
            break
        start += n
        time.sleep(PAUSE)
    books = list(works.values())
    return books, (total - (seen - len(books)) if seen >= total else total)


def fetch_top_lists(pid: str) -> tuple[list[dict], int]:
    """不登录时：三份前 10 合起来的图书作品，按出版年份新到旧（同一年照出版时间列表的先后），和豆瓣报的总数。
    同一部书在几份里的字段互相补齐，先出现的为准。"""
    by_time, t1 = _works_list(pid, "time")
    by_collection, t2 = _works_list(pid, "collection")
    hot, t3 = _hot_list(pid)
    merged: dict[str, dict] = {}
    for s in by_time + by_collection + hot:
        cur = merged.setdefault(str(s["id"]), {})
        for k, v in s.items():
            if cur.get(k) in (None, "", []) and v not in (None, "", []):
                cur[k] = v
    order = {str(s["id"]): i for i, s in enumerate(by_time)}

    def key(w: dict):
        year = str(w.get("year") or "")
        return (-int(year) if year.isdigit() else 0, order.get(str(w["id"]), len(order)), str(w["id"]))

    return sorted(merged.values(), key=key), max(t1, t2, t3)


def cover_file(subject: dict) -> str | None:
    m = COVER_FILE.search(subject.get("cover_url") or "")
    return m.group(1) if m else None


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """JPEG 的像素尺寸 (宽, 高)，从帧头（SOF）里读；认不出来返回 None。"""
    if not data.startswith(b"\xff\xd8"):
        return None
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        # SOF0–SOF15，去掉不是帧头的 DHT(C4)、JPG(C8)、DAC(CC)。
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if i + 9 > len(data):
                return None
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return (w, h) if w and h else None
        i += 2 + length
    return None


def save_works(conn, works: list[dict], seen_at: int) -> None:
    for pos, s in enumerate(works):
        conn.execute(
            """INSERT INTO douban_works (id, title, year, url, position, cover_file, raw, first_seen_at, last_seen_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET
                 title = excluded.title, year = excluded.year, url = excluded.url, position = excluded.position,
                 cover_file = excluded.cover_file, raw = excluded.raw, last_seen_at = excluded.last_seen_at""",
            (str(s["id"]), s["title"], str(s.get("year") or ""), s["url"], pos, cover_file(s),
             json.dumps(s, ensure_ascii=False), seen_at, seen_at),
        )
    conn.commit()


def fill_sizes(conn) -> None:
    """已存的封面还没记尺寸的，从存着的 JPEG 里补算。新下载的封面下载时就记了，这个只在启动时跑一次（main.py）。"""
    for row in conn.execute("SELECT id, cover FROM douban_works WHERE cover IS NOT NULL AND cover_width IS NULL").fetchall():
        size = jpeg_size(bytes(row["cover"]))
        if size:
            conn.execute("UPDATE douban_works SET cover_width = %s, cover_height = %s WHERE id = %s", (*size, row["id"]))
    conn.commit()


def fetch_covers(conn, seen_at: int) -> tuple[int, str]:
    """下载还没有、或者豆瓣已经换掉了的封面，返回下了几张和一句附注。"""
    rows = conn.execute(
        """SELECT id, cover_file FROM douban_works
           WHERE cover_file IS NOT NULL AND cover_fetched IS DISTINCT FROM cover_file AND last_seen_at >= %s
           ORDER BY position""",
        (seen_at,),
    ).fetchall()
    got, errors = 0, []
    for row in rows:
        try:
            data = _get(COVER_URL.format(file=row["cover_file"]), referer=COVER_REFERER, limit=MAX_COVER_BYTES)
        except FetchError as e:
            errors.append(str(e))
            continue
        size = jpeg_size(data)
        if not size:
            errors.append(f"{row['cover_file']} 不是认得出尺寸的 JPEG")
            continue
        conn.execute("UPDATE douban_works SET cover = %s, cover_fetched = %s, cover_width = %s, cover_height = %s WHERE id = %s",
                     (data, row["cover_file"], size[0], size[1], row["id"]))
        conn.commit()
        got += 1
        time.sleep(PAUSE)
    return got, (f"；{len(errors)} 张封面没下成，如 {errors[0]}" if errors else "")


def fetch_details(conn, seen_at: int, since: int) -> tuple[int, str]:
    """取 API 还在给的作品（last_seen_at 不早于上次取全量的时间 since）的详细信息，返回取了几部和一句附注。
    按 since 而不按本轮见没见到：凑不齐的那几轮里没见到的作品照旧在显示，也要有详细信息。
    没有的、或者上次取过已满一个常规间隔的才取，所以一小时后重试的那几轮不会把详细信息再取一遍。"""
    stale_before = seen_at - every() + RETRY
    rows = conn.execute(
        """SELECT id FROM douban_works
           WHERE last_seen_at >= %s AND (detail IS NULL OR detail_at <= %s) ORDER BY position""",
        (since, stale_before),
    ).fetchall()
    got, errors = 0, []
    for row in rows:
        try:
            d = json.loads(_get(BOOK_URL.format(id=row["id"]), referer=BOOK_REFERER))
            detail = {k: d[k] for k in DETAIL_KEYS if k in d}
            if "title" not in d:
                raise FetchError(f"条目 {row['id']} 的详细信息里没有书名")
        except FetchError as e:
            errors.append(str(e))
            continue
        except (ValueError, TypeError) as e:
            errors.append(f"条目 {row['id']} 的详细信息认不出来：{e!r}")
            continue
        conn.execute("UPDATE douban_works SET detail = %s, detail_at = %s WHERE id = %s",
                     (json.dumps(detail, ensure_ascii=False), seen_at, row["id"]))
        conn.commit()
        got += 1
        time.sleep(PAUSE)
    return got, (f"；{len(errors)} 部的详细信息没取到，如 {errors[0]}" if errors else "")


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"douban: [{state}] {message}")
        _last_state = (state, message)


def every() -> int:
    return cfg(JOB, "every_seconds")


def parse_photos(page: str) -> list[dict]:
    """图库列表页里的图：[{id, file, width, height, caption}]，caption 是页面上的说明（豆瓣自己截断过）。认不出文件名的跳过。"""
    out = []
    for m in PHOTO_ITEM.finditer(page):
        body = m.group(2)
        f = PHOTO_FILE.search(body)
        if not f:
            continue
        size = PHOTO_SIZE.search(body)
        name = PHOTO_NAME.search(body)
        out.append({
            "id": m.group(1), "file": f.group(1),
            "width": int(size.group(1)) if size else None, "height": int(size.group(2)) if size else None,
            "caption": html.unescape(re.sub(r"<[^>]+>", "", name.group(1))).strip() if name else "",
        })
    return out


def fetch_photo_list(pid: str, cookies: dict) -> list[dict]:
    """人物图库的全部图，一页页翻到没有新的为止。"""
    out: list[dict] = []
    seen: set[str] = set()
    start = 0
    for _ in range(MAX_PHOTO_PAGES):
        page = _get(PHOTOS_URL.format(pid=pid, start=start), referer=PHOTOS_REFERER.format(pid=pid), limit=2 << 20,
                    cookies=cookies or None).decode("utf-8", "replace")
        fresh = [p for p in parse_photos(page) if p["id"] not in seen]
        if not fresh:
            break
        out += fresh
        seen.update(p["id"] for p in fresh)
        start += len(fresh)
        time.sleep(PAUSE)
    return out


def parse_photo_title(page: str) -> str | None:
    """图详情页上完整的标题；是图详情页（页面里有这张图）但没有说明那一块（没填标题）是空串，认不出这是图详情页（被验证页拦了之类）是 None。"""
    m = PHOTO_TITLE.search(page)
    if not m:
        return "" if "/view/photo/" in page else None
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", m.group(1)))).strip()


def fetch_photo_titles(conn, pid: str, seen_at: int) -> str:
    """每张图的完整标题（图库列表页上的被截断了），存进 title；取不到的这张保留上次的。返回一句附注（有取不到的才有）。"""
    failed = 0
    for row in conn.execute("SELECT id FROM douban_photos WHERE last_seen_at >= %s ORDER BY position", (seen_at,)).fetchall():
        try:
            page = _get(PHOTO_PAGE_URL.format(pid=pid, id=row["id"]), referer=PHOTOS_REFERER.format(pid=pid), limit=2 << 20,
                        cookies=creds.cookies(SESSION) or None).decode("utf-8", "replace")
        except (FetchError, NoCreations):
            failed += 1
            continue
        title = parse_photo_title(page)
        if title is None:
            failed += 1
            continue
        conn.execute("UPDATE douban_photos SET title = %s WHERE id = %s", (title, row["id"]))
        conn.commit()
        time.sleep(PAUSE)
    return f"；{failed} 张图的完整标题没取到" if failed else ""


def save_photos(conn, photos: list[dict], seen_at: int) -> None:
    for pos, p in enumerate(photos):
        conn.execute(
            """INSERT INTO douban_photos (id, file, caption, width, height, position, first_seen_at, last_seen_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET file = excluded.file, caption = excluded.caption, width = excluded.width,
                 height = excluded.height, position = excluded.position, last_seen_at = excluded.last_seen_at""",
            (p["id"], p["file"], p["caption"], p["width"], p["height"], pos, seen_at, seen_at))
    conn.commit()


def fetch_photo_images(conn, seen_at: int) -> tuple[int, str]:
    """下载还没有、或者豆瓣换了文件的图（l 和 m 两档），返回下了几张和一句附注。"""
    rows = conn.execute(
        "SELECT id, file FROM douban_photos WHERE last_seen_at >= %s AND image_fetched IS DISTINCT FROM file ORDER BY position", (seen_at,)).fetchall()
    got, errors = 0, []
    for row in rows:
        try:
            big = _get(PHOTO_IMAGE_URL.format(size="l", file=row["file"]), referer=PHOTO_IMAGE_REFERER, limit=MAX_PHOTO_BYTES)
            thumb = _get(PHOTO_IMAGE_URL.format(size="m", file=row["file"]), referer=PHOTO_IMAGE_REFERER, limit=MAX_PHOTO_BYTES)
        except FetchError as e:
            errors.append(str(e))
            continue
        size = jpeg_size(big)
        if not size or not jpeg_size(thumb):
            errors.append(f"{row['file']} 不是认得出尺寸的 JPEG")
            continue
        conn.execute("UPDATE douban_photos SET image = %s, thumb = %s, image_width = %s, image_height = %s, image_fetched = %s WHERE id = %s",
                     (big, thumb, size[0], size[1], row["file"], row["id"]))
        conn.commit()
        got += 1
        time.sleep(PAUSE)
    return got, (f"；{len(errors)} 张图库图片没下成，如 {errors[0]}" if errors else "")


def fetch_photos(conn, pid: str, seen_at: int) -> tuple[int, str]:
    """人物图库：列表和图。取不到不影响作品列表，返回 (这一轮下了几张图, 一句附注)；还有图没下成的，附注里写明（run 据此一小时后再试）。"""
    login = creds.cookies(SESSION)
    try:
        photos = fetch_photo_list(pid, login)
    except NoCreations as e:
        return 0, f"；图库没取成（{e}），用的是上次存的"
    except FetchError as e:
        return 0, f"；图库没取成（{e}），用的是上次存的"
    save_photos(conn, photos, seen_at)
    # 列表翻完才算取过一次全量：没翻完的不能当成没了的图已经不在图库里。
    kv_set(conn, "douban:photos_last_full_list_at", seen_at)
    got, note = fetch_photo_images(conn, seen_at)
    note += fetch_photo_titles(conn, pid, seen_at)
    return got, f"；图库 {len(photos)} 张，本轮下载 {got} 张{note}"


def fetch_works(pid: str) -> tuple[list[dict], int, str]:
    """全部图书作品和总数，再加一句是怎么取的：有登录 cookie 就取「全部作品」网页，取不到或者没有就退回三份前 10。"""
    login = creds.cookies(SESSION)
    if not login.get("dbcl2"):
        return *fetch_top_lists(pid), "还没有豆瓣登录 cookie（后台「凭据」里填），用的是不登录的三份前 10"
    try:
        return *fetch_creations(pid, login), "带登录取的全部作品"
    except NoCreations as e:
        return *fetch_top_lists(pid), f"带登录取全部作品没成（{e}），用的是不登录的三份前 10"


def run(conn) -> int | None:
    """跑一轮。按常规间隔再跑就返回 None；要另定重试时间就返回多少秒后再跑。"""
    started = now()
    try:
        works, total, how = fetch_works(str(cfg(JOB, "personage")))
    except FetchError as e:
        _report(conn, "error", f"取作品失败：{e}")
        return RETRY
    save_works(conn, works, started)
    # 凑齐了才算取过一次全量：凑不齐时没拿到的那几部不能当成已经不在人物页上了。
    complete = len(works) >= total
    if complete:
        kv_set(conn, "douban:last_full_list_at", started)
    since = int(kv_get(conn, "douban:last_full_list_at", "0"))
    got, note = fetch_covers(conn, started)
    details, detail_note = fetch_details(conn, started, since)
    note += detail_note
    photo_got, photo_note = fetch_photos(conn, str(cfg(JOB, "personage")), started)
    note += photo_note
    photos_missing = conn.execute(
        "SELECT COUNT(*) AS n FROM douban_photos WHERE last_seen_at >= %s AND image_fetched IS DISTINCT FROM file",
        (int(kv_get(conn, "douban:photos_last_full_list_at", "0")),)).fetchone()["n"]
    missing = conn.execute(
        "SELECT COUNT(*) AS n FROM douban_works"
        " WHERE last_seen_at >= %s AND cover_file IS NOT NULL AND cover_fetched IS DISTINCT FROM cover_file",
        (started,),
    ).fetchone()["n"]
    details_missing = conn.execute(
        "SELECT COUNT(*) AS n FROM douban_works WHERE last_seen_at >= %s AND detail IS NULL", (since,)
    ).fetchone()["n"]
    if not complete:
        # 凑不齐多半是没登录、三份前 10 合起来不够了，重试解决不了，按常规间隔再来（登录由 douban_login 盯着，
        # 所有者在后台重填了会马上叫醒这个任务）；但封面、详细信息没取到的还是一小时后再试。
        _report(conn, "error", f"只凑到 {len(works)}/{total} 部（{how}），没凑到的照旧显示上次的；"
                         f"本轮下载封面 {got} 张、取详细信息 {details} 部{note}", works=len(works), total=total,
                covers_missing=missing, details_missing=details_missing)
        return RETRY if missing or details_missing or photos_missing else None
    _report(conn, "ok", f"作品 {len(works)} 部（{how}），本轮下载封面 {got} 张、取详细信息 {details} 部{note}", works=len(works),
            covers_missing=missing, details_missing=details_missing, photos_missing=photos_missing)
    # 有封面没下成、详细信息没取到、图库的图没下成，就过一会儿再试，不等常规间隔。
    return RETRY if missing or details_missing or photos_missing else None
