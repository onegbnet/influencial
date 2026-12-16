"""Flickr：所有者的照片和视频、相册（album，接口里叫 photoset）、合集（collection），前端「影像」栏用。

用官方 API，只要 API key（公开内容不用 OAuth，没有登录态要保活）。每轮三步，前一步存下了才走下一步：
- 照片流（`flickr.people.getPhotos`）从头翻到尾（一页 500 条），刷新标题、描述、标签和各尺寸的地址；
- 相册列表（`flickr.photosets.getList`），每本相册的成员（`flickr.photosets.getPhotos`）只在相册的更新时间变了、或还没取过时重取；
- 合集（`flickr.collections.getTree`）一次拿整棵树，展开成一行一个合集，记下父合集和在兄弟里的顺序。
三样都是没了的靠 last_seen_at 判断，不删行。后两步出错不影响已经存下的照片，这一轮记 error、一小时后重试。
照片的拍摄参数（EXIF）和地点名一张要一次接口，另由 flickr_details.py 慢慢取；这里的列表顺带要经纬度（extras 的 geo），它看这个决定要不要取地点。
图不下载：各尺寸的地址都是 live.staticflickr.com 上的公开文件，前端经本站的图片代理取；相册封面就是它的主照片，用照片那份尺寸。
"""

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import creds
from common import cfg, load_secrets, log, now, user_agent
from store import kv_set, set_status

JOB = "flickr"
API = "https://api.flickr.com/services/rest/"
# 取哪些尺寸，用 Flickr 自己的叫法（接口的 url_{名}，也是 Flickr「全部尺寸」页地址里的那几个字母）：
# sq 方 75、q 方 150、t 长边 100、s 240、n 320、w 400、m 500、z 640、c 800、l 1024、h 1600、k 2048、o 原图。
# 3K 以上不取：Flickr 不让 Cloudflare 的机房 IP 下载（回 429），前端的图片代理取不到，所以前端最大用到 k（所有者定的）；
# 原图同样取不到，存着只当数据。照片没有的尺寸（太小、原图不公开）接口不给。
SIZES = ("sq", "q", "t", "s", "n", "w", "m", "z", "c", "l", "h", "k", "o")
# 列表接口顺带给的字段：各尺寸的地址和像素尺寸、描述、拍摄和上传时间、标签、媒体类型、经纬度（没有地点的是 0）。
EXTRAS = ",".join(f"url_{s}" for s in SIZES) + ",description,date_taken,date_upload,last_update,tags,media,original_format,o_dims,geo"
PER_PAGE = 500
# 翻页的保险：翻到这么多页还没完，就是接口的总页数不对劲了。
MAX_PAGES = 200
LIMIT = 8 << 20
PAUSE = 1.0
# 连不上、响应传到一半断了：同一个请求当场再取几次。一页坏了整份列表就作废，不值得为它等一小时。
ATTEMPTS = 3
ATTEMPT_PAUSE = 5.0
# 取不到时隔多久再试，不等常规间隔。
RETRY = 3600
# API key 无效、过期：Flickr 的错误码 100；被拒也可能是 HTTP 401/403。
BAD_KEY_CODES = {100}


class FetchError(Exception):
    """取不到。code 是 Flickr 回的错误码（接口回了 stat=fail 时才有），网络、HTTP 层面的错误是 None。"""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class _Broken(FetchError):
    """连接或响应内容坏了，重取可能就好。"""


class AuthError(Exception):
    pass


def every() -> int:
    return cfg(JOB, "every_seconds")


def _get(url: str, method: str) -> dict:
    """取一次、解析。HTTP 的错误码和超大响应直接抛（限流时不能接着请求），连接和内容坏了的抛 _Broken 让上层重取。"""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": user_agent()}), timeout=60) as resp:
            data = resp.read(LIMIT + 1)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise AuthError(f"HTTP {e.code}")
        raise FetchError(f"HTTP {e.code}：{method}")
    except (http.client.HTTPException, OSError) as e:
        raise _Broken(f"连不上：{method}（{e}）")
    if len(data) > LIMIT:
        raise FetchError(f"超过 {LIMIT} 字节：{method}")
    try:
        # 连接提前断开时 read(n) 不报错、只给半截，在这里才看得出来。
        return json.loads(data)
    except ValueError as e:
        raise _Broken(f"不是 JSON：{method}（收到 {len(data)} 字节，{e}）")


def _call(key: str, method: str, **params) -> dict:
    q = {"method": method, "api_key": key, "format": "json", "nojsoncallback": 1, **params}
    url = API + "?" + urllib.parse.urlencode(q)
    for attempt in range(1, ATTEMPTS + 1):
        try:
            d = _get(url, method)
            break
        except _Broken as e:
            if attempt == ATTEMPTS:
                raise
            log(f"flickr: 第 {attempt} 次没取成，重取：{e}")
            time.sleep(ATTEMPT_PAUSE)
    if d.get("stat") != "ok":
        code = d.get("code")
        if code in BAD_KEY_CODES:
            raise AuthError(f"code {code}：{d.get('message')}")
        raise FetchError(f"{method} 报错 code {code}：{d.get('message')}", code)
    return d


def _size(p: dict, s: str) -> dict | None:
    """一个尺寸的地址和像素尺寸；这个尺寸 Flickr 没给（比如原图不公开）就是 None。"""
    url = p.get(f"url_{s}")
    if not url:
        return None
    try:
        return {"url": url, "width": int(p[f"width_{s}"]), "height": int(p[f"height_{s}"])}
    except (KeyError, TypeError, ValueError):
        return None


def _photo(p: dict) -> dict:
    desc = p.get("description")
    if isinstance(desc, dict):
        desc = desc.get("_content")
    sizes = {s: _size(p, s) for s in SIZES}
    return {
        "id": str(p["id"]),
        "title": p.get("title") or "",
        "description": desc or "",
        "media": "video" if p.get("media") == "video" else "photo",
        # Flickr 给的是相机本地时间的 YYYY-MM-DD HH:MM:SS，没有时区，按文本存。
        "date_taken": p.get("datetaken") or "",
        "uploaded_at": int(p.get("dateupload") or 0),
        "updated_at": int(p.get("lastupdate") or 0),
        "tags": [t for t in (p.get("tags") or "").split() if t],
        "sizes": {s: v for s, v in sizes.items() if v},
        "raw": p,
    }


def _all_pages(key: str, method: str, outer: str, inner: str, what: str, **params) -> list[dict]:
    """把一个分页的列表接口翻完，返回原样的条目。有一页没拿到（接口报错）就整个作废，不拿半份列表判断谁没了。"""
    out, page, pages = [], 1, 1
    while page <= pages:
        d = _call(key, method, per_page=PER_PAGE, page=page, **params)
        try:
            box = d[outer]
            pages = int(box["pages"])
            out += list(box[inner])
        except (KeyError, TypeError, ValueError) as e:
            raise FetchError(f"{what}的响应认不出来：{e!r}")
        page += 1
        if page > MAX_PAGES:
            raise FetchError(f"{what}翻了 {MAX_PAGES} 页还没完，总页数 {pages} 不对劲")
        if page <= pages:
            time.sleep(PAUSE)
    return out


def fetch_photos(key: str, user_id: str) -> list[dict]:
    try:
        return [_photo(p) for p in _all_pages(key, "flickr.people.getPhotos", "photos", "photo", "照片列表",
                                              user_id=user_id, extras=EXTRAS)]
    except (KeyError, TypeError, ValueError) as e:
        raise FetchError(f"照片列表的条目认不出来：{e!r}")


def _text(v) -> str:
    """Flickr 的文本字段有时是字符串、有时是 {"_content": …}。"""
    return (v.get("_content") if isinstance(v, dict) else v) or ""


def _album(a: dict, position: int, user_id: str) -> dict:
    return {
        "id": str(a["id"]),
        "owner": str(a.get("owner") or user_id),
        "title": _text(a.get("title")),
        "description": _text(a.get("description")),
        # 在所有者相册列表里的顺序（0 是排在最前的），所有者在 Flickr 上怎么排就是怎么排。
        "position": position,
        "primary_photo": str(a.get("primary") or ""),
        "photo_count": int(a.get("photos") or 0),
        "video_count": int(a.get("videos") or 0),
        "created_at": int(a.get("date_create") or 0),
        "updated_at": int(a.get("date_update") or 0),
        "raw": a,
    }


def fetch_albums(key: str, user_id: str) -> list[dict]:
    items = _all_pages(key, "flickr.photosets.getList", "photosets", "photoset", "相册列表", user_id=user_id)
    try:
        return [_album(a, i, user_id) for i, a in enumerate(items)]
    except (KeyError, TypeError, ValueError) as e:
        raise FetchError(f"相册列表的条目认不出来：{e!r}")


def save_albums(conn, albums: list[dict], seen_at: int) -> None:
    """存相册本身；成员另由 fetch_members 取，这里不动 photos、photos_for。"""
    for a in albums:
        conn.execute(
            "INSERT INTO flickr_albums (id, owner, title, description, position, primary_photo, photo_count, video_count,"
            " created_at, updated_at, raw, first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET owner = excluded.owner, title = excluded.title, description = excluded.description,"
            " position = excluded.position, primary_photo = excluded.primary_photo, photo_count = excluded.photo_count,"
            " video_count = excluded.video_count, created_at = excluded.created_at, updated_at = excluded.updated_at,"
            " raw = excluded.raw, last_seen_at = excluded.last_seen_at",
            (a["id"], a["owner"], a["title"], a["description"], a["position"], a["primary_photo"], a["photo_count"],
             a["video_count"], a["created_at"], a["updated_at"], json.dumps(a["raw"], ensure_ascii=False), seen_at, seen_at),
        )
    conn.commit()


def fetch_members(conn, key: str, user_id: str, seen_at: int) -> tuple[int, list[str]]:
    """给这一轮还在列表里、更新时间变了（或还没取过成员）的相册取成员，按相册里的顺序存照片号。
    返回（取了几本，没取成的说明）；没取成的下一轮接着取。"""
    rows = conn.execute(
        "SELECT id, updated_at FROM flickr_albums WHERE last_seen_at >= %s AND (photos IS NULL OR photos_for IS DISTINCT FROM updated_at)"
        " ORDER BY position",
        (seen_at,),
    ).fetchall()
    got, errors = 0, []
    for r in rows:
        try:
            ids = [str(p["id"]) for p in _all_pages(key, "flickr.photosets.getPhotos", "photoset", "photo", f"相册 {r['id']} 的成员",
                                                    photoset_id=r["id"], user_id=user_id)]
        except FetchError as e:
            errors.append(str(e))
            continue
        except (KeyError, TypeError) as e:
            errors.append(f"相册 {r['id']} 的成员认不出来：{e!r}")
            continue
        conn.execute("UPDATE flickr_albums SET photos = %s, photos_for = %s WHERE id = %s", (json.dumps(ids), r["updated_at"], r["id"]))
        conn.commit()
        got += 1
        time.sleep(PAUSE)
    return got, errors


def fetch_collections(key: str, user_id: str) -> list[dict]:
    """合集的整棵树展开成一行一个：parent_id 是父合集（顶层是 None），position 是在兄弟里的顺序，
    albums 是直接放在这个合集里的相册（Flickr 上一个合集里要么全是相册、要么全是子合集）。"""
    d = _call(key, "flickr.collections.getTree", user_id=user_id)
    out: list[dict] = []

    def walk(items, parent):
        for i, c in enumerate(items):
            cid = str(c["id"])
            out.append({
                "id": cid,
                "owner": user_id,
                "parent_id": parent,
                "position": i,
                "title": _text(c.get("title")),
                "description": _text(c.get("description")),
                "albums": [str(a["id"]) for a in c.get("set") or []],
                "icon_large": c.get("iconlarge") or "",
                "icon_small": c.get("iconsmall") or "",
                # 子合集各自有一行，这里不重复存。
                "raw": {k: v for k, v in c.items() if k != "collection"},
            })
            walk(c.get("collection") or [], cid)

    try:
        walk((d.get("collections") or {}).get("collection") or [], None)
    except (KeyError, TypeError, AttributeError) as e:
        raise FetchError(f"合集的响应认不出来：{e!r}")
    return out


def save_collections(conn, cols: list[dict], seen_at: int) -> None:
    for c in cols:
        conn.execute(
            "INSERT INTO flickr_collections (id, owner, parent_id, position, title, description, albums, icon_large, icon_small, raw,"
            " first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET owner = excluded.owner, parent_id = excluded.parent_id, position = excluded.position,"
            " title = excluded.title, description = excluded.description, albums = excluded.albums, icon_large = excluded.icon_large,"
            " icon_small = excluded.icon_small, raw = excluded.raw, last_seen_at = excluded.last_seen_at",
            (c["id"], c["owner"], c["parent_id"], c["position"], c["title"], c["description"], json.dumps(c["albums"]),
             c["icon_large"], c["icon_small"], json.dumps(c["raw"], ensure_ascii=False), seen_at, seen_at),
        )
    conn.commit()


def save_photos(conn, photos: list[dict], seen_at: int) -> None:
    for p in photos:
        conn.execute(
            "INSERT INTO flickr_photos (id, title, description, media, date_taken, uploaded_at, updated_at, tags, sizes, raw,"
            " first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET title = excluded.title, description = excluded.description, media = excluded.media,"
            " date_taken = excluded.date_taken, uploaded_at = excluded.uploaded_at, updated_at = excluded.updated_at,"
            " tags = excluded.tags, sizes = excluded.sizes, raw = excluded.raw, last_seen_at = excluded.last_seen_at",
            (p["id"], p["title"], p["description"], p["media"], p["date_taken"], p["uploaded_at"], p["updated_at"],
             json.dumps(p["tags"], ensure_ascii=False), json.dumps(p["sizes"]), json.dumps(p["raw"], ensure_ascii=False),
             seen_at, seen_at),
        )
    conn.commit()


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"flickr: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    """跑一轮。按常规间隔再跑就返回 None；要另定重试时间就返回多少秒后再跑。"""
    secrets = load_secrets()
    key = creds.get("FLICKR_API_KEY")
    if not key:
        _report(conn, "no_secret", "还没有 Flickr 的 API key：要所有者在后台「凭据」里填")
        return RETRY
    # 所有者的用户号（NSID）：config.json 里填了优先；没填就用 运维随 key 一起放进凭证文件的 FLICKR_USER_ID。
    user_id = str(cfg(JOB, "user_id") or "") or secrets.get("FLICKR_USER_ID", "")
    if not user_id:
        _report(conn, "error", "还不知道所有者的 Flickr 用户号：填 config.json 的 flickr.user_id，或凭证文件里的 FLICKR_USER_ID")
        return RETRY
    started = now()
    try:
        photos = fetch_photos(key, user_id)
    except AuthError as e:
        return _bad_key(conn, e)
    except FetchError as e:
        _report(conn, "error", f"取照片列表失败：{e}")
        return RETRY
    save_photos(conn, photos, started)
    kv_set(conn, "flickr:last_full_list_at", started)
    videos = sum(1 for p in photos if p["media"] == "video")
    counts = {"photos": len(photos) - videos, "videos": videos}
    parts = [f"照片 {counts['photos']} 张、视频 {videos} 个"]
    errors: list[str] = []
    try:
        albums = fetch_albums(key, user_id)
        save_albums(conn, albums, started)
        kv_set(conn, "flickr:albums_last_full_list_at", started)
        got, member_errors = fetch_members(conn, key, user_id, started)
        counts["albums"] = len(albums)
        parts.append(f"相册 {len(albums)} 本（本轮取成员 {got} 本）")
        if member_errors:
            errors.append(f"{len(member_errors)} 本相册的成员没取到，如 {member_errors[0]}")
    except AuthError as e:
        return _bad_key(conn, e)
    except FetchError as e:
        errors.append(f"取相册列表失败：{e}")
    try:
        cols = fetch_collections(key, user_id)
        save_collections(conn, cols, started)
        kv_set(conn, "flickr:collections_last_full_list_at", started)
        counts["collections"] = len(cols)
        parts.append(f"合集 {len(cols)} 个")
    except AuthError as e:
        return _bad_key(conn, e)
    except FetchError as e:
        errors.append(f"取合集失败：{e}")
    if errors:
        _report(conn, "error", "，".join(parts) + "；" + "；".join(errors), **counts)
        return RETRY
    _report(conn, "ok", "，".join(parts), **counts)
    return None


def _bad_key(conn, e: Exception) -> int:
    _report(conn, "auth_invalid", f"API key 被拒（{e}）：要所有者在 flickr.com/services/apps 看一眼、在后台「凭据」里填")
    return RETRY
