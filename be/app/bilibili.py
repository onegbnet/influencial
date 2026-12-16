"""B站：所有者（UID 在 config.json 的 bilibili.mid）的全部投稿，和他的合集、系列，前端「影像」栏和视频页用。

每轮两步，前一步出错不耽误后一步：
- **合集和系列**（不用登录）：`x/polymer/web-space/seasons_series_list` 列出他的合集（season）和系列（series），
  每个再翻完它的视频（合集 `seasons_archives_list`、系列 `x/series/archives`），按里面的顺序存视频号；视频本身也存进视频表。
- **全部投稿**：`x/space/wbi/arc/search` 翻完，要 wbi 签名；B站对机房 IP 不登录回 412 或 -352（风控），
  所以有登录 cookie 就带上（所有者在后台扫码登录的那一整套，bilibili_login.py 负责续期；没扫过码时用 凭证文件里的
  BILIBILI_SESSDATA）。没有就只靠合集和系列，状态里说要登录；带了还说没登录（-101）就是登录失效了，记 auth_invalid，要所有者在后台重新扫码。
  带着登录 cookie 连仅自己可见的稿件也列得出来（条目的 is_self_view），访客打不开，跳过不存。
视频、合集都是没了的靠 last_seen_at 判断，不删行。只有「该取的列表都取全了」那一轮才挪 bilibili:last_full_list_at：
配了登录 cookie 就要全部投稿取成，没配就合集和系列取成就算——免得登录一失效，只在投稿列表里的视频全被当成没了。
封面不下载：存 i0.hdslb.com 上的地址，前端经本站的图片代理取（B站图床认 Referer，从别的网站直接引用回 403）。
"""

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import creds
from common import cfg, log, now
from store import kv_set, set_status

JOB = "bilibili"
API = "https://api.bilibili.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
LIMIT = 8 << 20
PAUSE = 1.0
RETRY = 3600
# 翻页的保险：翻到这么多页还没完，就是接口的总数不对劲了。
MAX_PAGES = 100
# 投稿列表一页最多 50 条，合集、系列一页最多 100 条。
UPLOAD_PAGE = 50
ARCHIVE_PAGE = 100
# 登录 cookie 无效：-101 账号未登录。机房 IP 被拦：HTTP 412，或 -352 风控校验失败、-412 请求被拦截。
NOT_LOGGED_IN = -101
BLOCKED_CODES = {-352, -412}
# 合集没设封面时 B站给的默认图，地址里都有这一段。
DEFAULT_COVER = "/templar/york-static/"
# wbi 签名的混淆表（B站网页端的固定表，见 bilibili-API-collect 的 wbi 文档）。
MIXIN = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
         37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52]


class FetchError(Exception):
    pass


class Blocked(FetchError):
    """B站拦了这次请求（多半是机房 IP 没登录）。"""


class AuthError(Exception):
    pass


def every() -> int:
    return cfg(JOB, "every_seconds")


class Client:
    """一轮里共用的请求：先访问一次首页拿匿名的 buvid3（不带它的接口请求更容易被拦），有登录 cookie 就一起带上。"""

    def __init__(self, mid: str, cookies: dict | None = None):
        self.mid = mid
        self.cookies = dict(cookies or {})
        self.mixin_key = None

    def _open(self, url: str, referer: str) -> bytes:
        headers = {"User-Agent": UA, "Referer": referer}
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
                for h in resp.headers.get_all("Set-Cookie") or []:
                    name, _, rest = h.partition("=")
                    if name.strip() == "buvid3":
                        self.cookies["buvid3"] = rest.split(";", 1)[0]
                data = resp.read(LIMIT + 1)
        except urllib.error.HTTPError as e:
            if e.code == 412:
                raise Blocked(f"HTTP 412：{urlparse_path(url)}")
            raise FetchError(f"HTTP {e.code}：{urlparse_path(url)}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise FetchError(f"连不上：{urlparse_path(url)}（{e}）")
        if len(data) > LIMIT:
            raise FetchError(f"超过 {LIMIT} 字节：{urlparse_path(url)}")
        return data

    def warm_up(self) -> None:
        if "buvid3" not in self.cookies:
            self._open("https://www.bilibili.com/", "https://www.bilibili.com/")

    def get(self, path: str, params: dict, referer: str | None = None) -> dict:
        url = API + path + "?" + urllib.parse.urlencode(params)
        data = self._open(url, referer or f"https://space.bilibili.com/{self.mid}")
        try:
            d = json.loads(data)
        except ValueError as e:
            raise FetchError(f"不是 JSON：{path}（{e}）")
        code = d.get("code")
        if code == NOT_LOGGED_IN and "SESSDATA" in self.cookies:
            raise AuthError(f"code {code}：{d.get('message')}")
        if code in BLOCKED_CODES:
            raise Blocked(f"{path} 被拦 code {code}：{d.get('message')}")
        if code != 0:
            raise FetchError(f"{path} 报错 code {code}：{d.get('message')}")
        return d.get("data") or {}

    def signed(self, path: str, params: dict) -> dict:
        """wbi 签名：用 nav 接口给的两段 key 按固定表打乱，拼上参数和时间戳算 md5。"""
        if self.mixin_key is None:
            nav = self.get("/x/web-interface/nav", {}, "https://www.bilibili.com/") if "SESSDATA" in self.cookies \
                else self._nav_anonymous()
            img = nav["wbi_img"]["img_url"].rsplit("/", 1)[1].split(".")[0]
            sub = nav["wbi_img"]["sub_url"].rsplit("/", 1)[1].split(".")[0]
            self.mixin_key = "".join((img + sub)[i] for i in MIXIN)[:32]
        return self.get(path, sign(params, self.mixin_key, int(time.time())))

    def _nav_anonymous(self) -> dict:
        # 没登录时 nav 回 -101，但签名用的 key 照样在 data 里。
        url = API + "/x/web-interface/nav"
        d = json.loads(self._open(url, "https://www.bilibili.com/"))
        return d.get("data") or {}


def urlparse_path(url: str) -> str:
    return urllib.parse.urlparse(url).path


def sign(params: dict, mixin_key: str, wts: int) -> dict:
    p = dict(params, wts=wts)
    p = {k: "".join(ch for ch in str(v) if ch not in "!'()*") for k, v in sorted(p.items())}
    q = urllib.parse.urlencode(p)
    return {**p, "w_rid": hashlib.md5((q + mixin_key).encode()).hexdigest()}


def _https(url: str) -> str:
    return "https:" + url[5:] if url.startswith("http:") else ("https:" + url if url.startswith("//") else url)


def _length(s: str) -> int:
    """投稿列表给的时长是「72:04」「1:02:03」这样的文本，换成秒。"""
    total = 0
    try:
        for part in str(s).split(":"):
            total = total * 60 + int(part)
    except ValueError:
        return 0
    return total


def _video_from_upload(v: dict) -> dict:
    return {
        "bvid": v["bvid"], "aid": int(v.get("aid") or 0), "title": v.get("title") or "",
        "description": v.get("description") or "", "cover": _https(v.get("pic") or ""),
        "duration": _length(v.get("length") or ""), "published_at": int(v.get("created") or 0),
        "view_count": int(v.get("play") or 0) if str(v.get("play") or "").isdigit() else None, "raw": v,
    }


def _video_from_archive(v: dict) -> dict:
    return {
        "bvid": v["bvid"], "aid": int(v.get("aid") or 0), "title": v.get("title") or "",
        "description": v.get("desc") or "", "cover": _https(v.get("pic") or ""),
        "duration": int(v.get("duration") or 0), "published_at": int(v.get("pubdate") or v.get("ctime") or 0),
        "view_count": int((v.get("stat") or {}).get("view") or 0) or None, "raw": v,
    }


def fetch_uploads(c: Client) -> tuple[list[dict], int]:
    """返回（公开的投稿，仅自己可见的个数）。带着所有者的登录 cookie 列得出仅自己可见的，访客打不开，不算。"""
    c.warm_up()
    out: list[dict] = []
    listed = hidden = 0
    for pn in range(1, MAX_PAGES + 1):
        d = c.signed("/x/space/wbi/arc/search", {"mid": c.mid, "ps": UPLOAD_PAGE, "pn": pn, "order": "pubdate",
                                                 # 网页端带的几项，不带更容易被风控
                                                 "dm_img_list": "[]", "dm_img_str": "V2ViR0wgMS4wIChPcGVuR0wgRVMgMi4wIENocm9taXVtKQ",
                                                 "dm_cover_img_str": "QU5HTEUgKEludGVsLCBJbnRlbChSKSBVSEQgR3JhcGhpY3MgNjMwKQ"})
        try:
            vlist = (d.get("list") or {}).get("vlist") or []
            total = int((d.get("page") or {}).get("count") or 0)
            listed += len(vlist)
            hidden += sum(1 for v in vlist if v.get("is_self_view"))
            out += [_video_from_upload(v) for v in vlist if not v.get("is_self_view")]
        except (KeyError, TypeError, ValueError) as e:
            raise FetchError(f"投稿列表认不出来：{e!r}")
        if not vlist or listed >= total:
            return out, hidden
        time.sleep(PAUSE)
    raise FetchError(f"投稿列表翻了 {MAX_PAGES} 页还没完")


def _archives(c: Client, path: str, params: dict, page_keys: tuple[str, str]) -> tuple[list[dict], dict]:
    """翻完一个合集或系列的视频，返回（视频，第一页的 data）。"""
    videos: list[dict] = []
    first: dict = {}
    for pn in range(1, MAX_PAGES + 1):
        d = c.get(path, {**params, page_keys[0]: pn, page_keys[1]: ARCHIVE_PAGE})
        first = first or d
        try:
            arch = d.get("archives") or []
            page = d.get("page") or {}
            total = int(page.get("total") or 0)
            videos += [_video_from_archive(v) for v in arch]
        except (KeyError, TypeError, ValueError) as e:
            raise FetchError(f"{path} 的视频认不出来：{e!r}")
        if not arch or len(videos) >= total:
            return videos, first
        time.sleep(PAUSE)
    raise FetchError(f"{path} 翻了 {MAX_PAGES} 页还没完")


def fetch_collections(c: Client) -> tuple[list[dict], list[dict]]:
    """返回（合集和系列，里面的视频）。合集的 id 记成 ss<号>、系列记成 sr<号>，两种号各自编号，可能撞。"""
    d = c.get("/x/polymer/web-space/seasons_series_list", {"mid": c.mid, "page_num": 1, "page_size": 20})
    lists = d.get("items_lists") or {}
    cols: list[dict] = []
    videos: list[dict] = []
    position = 0
    for kind, key in (("season", "seasons_list"), ("series", "series_list")):
        for s in lists.get(key) or []:
            meta = s.get("meta") or {}
            if kind == "season":
                sid = str(meta["season_id"])
                vids, _ = _archives(c, "/x/polymer/web-space/seasons_archives_list", {"mid": c.mid, "season_id": sid},
                                    ("page_num", "page_size"))
            else:
                sid = str(meta["series_id"])
                vids, _ = _archives(c, "/x/series/archives", {"mid": c.mid, "series_id": sid, "sort": "asc"}, ("pn", "ps"))
            # 合集多半没设封面（给的是 B站的默认图），系列根本没有封面：都拿第一个视频的封面。
            cover = _https(meta.get("cover") or "")
            if not cover or DEFAULT_COVER in cover:
                cover = vids[0]["cover"] if vids else ""
            cols.append({
                "id": ("ss" if kind == "season" else "sr") + sid, "kind": kind, "name": meta.get("name") or "",
                "description": meta.get("description") or "", "cover": cover,
                "position": position, "videos": [v["bvid"] for v in vids], "raw": meta,
            })
            position += 1
            videos += vids
            time.sleep(PAUSE)
    return cols, videos


def save_videos(conn, videos: list[dict], seen_at: int) -> None:
    for v in videos:
        conn.execute(
            "INSERT INTO bilibili_videos (bvid, aid, title, description, cover, duration, published_at, view_count, raw,"
            " first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            # 合集、系列给的条目没有简介，有就留着投稿列表给的。
            " ON CONFLICT (bvid) DO UPDATE SET aid = excluded.aid, title = excluded.title,"
            " description = CASE WHEN excluded.description <> '' THEN excluded.description ELSE bilibili_videos.description END,"
            " cover = excluded.cover, duration = CASE WHEN excluded.duration > 0 THEN excluded.duration ELSE bilibili_videos.duration END,"
            " published_at = excluded.published_at, view_count = COALESCE(excluded.view_count, bilibili_videos.view_count),"
            " raw = excluded.raw, last_seen_at = GREATEST(bilibili_videos.last_seen_at, excluded.last_seen_at)",
            (v["bvid"], v["aid"], v["title"], v["description"], v["cover"], v["duration"], v["published_at"], v["view_count"],
             json.dumps(v["raw"], ensure_ascii=False), seen_at, seen_at),
        )
    conn.commit()


def save_collections(conn, cols: list[dict], seen_at: int) -> None:
    for c in cols:
        conn.execute(
            "INSERT INTO bilibili_collections (id, kind, name, description, cover, position, videos, raw, first_seen_at, last_seen_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET kind = excluded.kind, name = excluded.name, description = excluded.description,"
            " cover = excluded.cover, position = excluded.position, videos = excluded.videos, raw = excluded.raw,"
            " last_seen_at = excluded.last_seen_at",
            (c["id"], c["kind"], c["name"], c["description"], c["cover"], c["position"], json.dumps(c["videos"]),
             json.dumps(c["raw"], ensure_ascii=False), seen_at, seen_at),
        )
    conn.commit()


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"bilibili: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    mid = str(cfg(JOB, "mid") or "")
    if not mid:
        _report(conn, "error", "还不知道所有者的 B站 UID：填 config.json 的 bilibili.mid")
        return RETRY
    login = creds.cookies("bilibili")
    sessdata = login.get("SESSDATA", "")
    c = Client(mid, login)
    started = now()
    parts: list[str] = []
    problems: list[str] = []
    counts: dict = {}
    cols_ok = False
    try:
        cols, col_videos = fetch_collections(c)
        save_videos(conn, col_videos, started)
        save_collections(conn, cols, started)
        kv_set(conn, "bilibili:collections_last_full_list_at", started)
        cols_ok = True
        counts["collections"] = len(cols)
        parts.append(f"合集和系列 {len(cols)} 个（{len(set(v['bvid'] for v in col_videos))} 个视频）")
    except FetchError as e:
        problems.append(f"取合集和系列失败：{e}")
    uploads_ok = False
    need_login = False
    try:
        ups, hidden = fetch_uploads(c)
        save_videos(conn, ups, started)
        uploads_ok = True
        parts.append(f"全部投稿 {len(ups)} 个" + (f"（另有 {hidden} 个仅自己可见，不算）" if hidden else ""))
    except AuthError as e:
        _report(conn, "auth_invalid", f"B站的登录失效了（{e}）：要所有者在后台「凭据」里重新扫码登录", **counts)
        return RETRY
    except Blocked as e:
        if sessdata:
            problems.append(f"带着登录 cookie 取全部投稿也被拦了（{e}）")
        else:
            need_login = True
            parts.append(f"全部投稿取不了：B站拦了不登录的请求（{e}），要所有者在后台「凭据」里扫码登录 B站")
    except FetchError as e:
        problems.append(f"取全部投稿失败：{e}")
    # 该取的都取全了才挪「全量列表」的时间：配了登录 cookie 就要投稿也取成。
    if cols_ok and (uploads_ok or not sessdata):
        kv_set(conn, "bilibili:last_full_list_at", started)
    counts["videos"] = conn.execute("SELECT count(*) AS n FROM bilibili_videos WHERE last_seen_at >= %s",
                                    (started,)).fetchone()["n"]
    message = "，".join(parts)
    if problems:
        _report(conn, "error", "；".join(([message] if message else []) + problems), **counts)
        return RETRY
    if need_login:
        _report(conn, "need_login", message, **counts)
        return None
    _report(conn, "ok", message, **counts)
    return None
