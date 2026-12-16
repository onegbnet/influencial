"""所有者的 Piwigo（gbhost 上，内网，只当网站的后端，见仓库 piwigo/README.md）：把公开的照片、相册、评论同步进数据源库，
网站按它渲染；图由接口进程现取。

- **公开不公开看照片的级别**：这里登录的是只读的普通用户，Piwigo 只给它级别 0（所有人）的照片和有这种照片的相册。
- 表跟 Flickr 的两张同样的结构（piwigo_photos、piwigo_albums），接口共用一套查询。评论存在照片的 raw 里。
- 合集在 Piwigo 里是只装相册的上层相册。直接装照片的收进相册表；合集是一小棵树，整棵存进 kv 的 `piwigo:collections`。
- 账号在容器数据卷的 `piwigo.env`（`PIWIGO_READER`、`PIWIGO_READER_PASSWORD`）；取图不用登录。
- Piwigo 的时间不带时区，发布时间、评论时间按它容器的时区（`TIMEZONE`）读。拍摄时间存的是拍摄地钟点，时区另记在插件的对照表里
  （没记的按 `config.json` 的 `piwigo.default_offset`）；这里一律换成 UTC 给出（`date_taken` 是带 `Z` 的时刻）。
"""

import datetime
import http.cookiejar
import json
import queue
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from fractions import Fraction
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from common import DATA, cfg, log, now
from store import kv_set, set_status

JOB = "piwigo"
ENV_FILE = DATA / "piwigo.env"
RETRY = 600
PAGE = 500
TIMEZONE = ZoneInfo("Asia/Shanghai")
# 网站的尺寸（简写是 Flickr 的）→ Piwigo 的缩略图档，一档对一档。大小按 Flickr 的设在 Piwigo 里（插件的 influencial.sizes），
# 所以 Piwigo 的档名跟 Flickr 的叫法对不上（它的 large 是 640，Flickr 的 large 是 1024 的 xxlarge）。
SIZES = {"sq": "square", "t": "thumb", "s": "2small", "n": "xsmall", "w": "small", "m": "medium", "z": "large", "c": "xlarge",
         "l": "xxlarge", "h": "3xlarge", "k": "4xlarge"}


class FetchError(Exception):
    pass


def every() -> int:
    return int(cfg(JOB, "every_seconds"))


def _base() -> str:
    return str(cfg(JOB, "base")).rstrip("/")


_HIT_PATH = re.compile(r"/(photo|album)/([1-9]\d{0,7})/?")
_hits: queue.Queue = queue.Queue(maxsize=1000)
_counting = threading.Lock()
_counter: threading.Thread | None = None


def count_visit(path: str) -> None:
    """正式站的照片页、相册页访问：给 Piwigo 里那一项的浏览次数加 1（浏览次数只记在 Piwigo，所有者定的）。
    不让记访问的请求等它；Piwigo 够不着、排队太长就丢掉这一次。"""
    global _counter
    m = _HIT_PATH.fullmatch(path or "")
    if not m:
        return
    with _counting:
        if _counter is None:
            _counter = threading.Thread(target=_count, daemon=True)
            _counter.start()
    try:
        _hits.put_nowait((m[1], int(m[2])))
    except queue.Full:
        pass


def _count() -> None:
    client = None
    while True:
        kind, ident = _hits.get()
        for attempt in (1, 2):   # 第二次是会话过期后重新登录
            try:
                client = client or Client()
                client("influencial.hit", kind=kind, id=ident)
                break
            except FetchError as e:
                client = None
                if attempt == 2:
                    log(f"{JOB}: 浏览次数没记上（{kind} {ident}）：{e}")
        _hits.task_done()


def open_video(path: str, byte_range: str | None):
    """视频网页版的响应对象（带 Range 就是其中一段，播放器拖进度条用）；超出范围抛 urllib.error.HTTPError 416。"""
    req = urllib.request.Request(f"{_base()}/{path}", headers={"Range": byte_range} if byte_range else {})
    try:
        return urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e:
        if e.code == 416:
            raise
        raise FetchError(f"{path} → HTTP {e.code}") from None
    except OSError as e:
        raise FetchError(f"{path} → {e}") from None


def strip_metadata(data: bytes) -> bytes:
    """去掉 JPEG 里的 EXIF、XMP（APP1）和 IPTC（APP13）段，图像和色彩配置原样。不是 JPEG 或读不懂的原样给。"""
    if data[:2] != b"\xff\xd8":
        return data
    keep, i = [data[:2]], 2
    while i + 4 <= len(data) and data[i] == 0xFF and data[i + 1] != 0xDA:   # DA 往后是图像数据
        end = i + 2 + int.from_bytes(data[i + 2:i + 4], "big")
        if data[i + 1] not in (0xE1, 0xED):
            keep.append(data[i:end])
        i = end
    return b"".join(keep) + data[i:]


def image(path: str) -> tuple[bytes, str]:
    """一张缩略图（Piwigo 第一次有人要时现做，做完存着）。"""
    try:
        with urllib.request.urlopen(f"{_base()}/{path}", timeout=60) as r:
            data, ctype = r.read(), r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raise FetchError(f"{path} → HTTP {e.code}") from None
    except OSError as e:
        raise FetchError(f"{path} → {e}") from None
    if not ctype.startswith("image/"):
        raise FetchError(f"{path} 回的不是图片（{ctype}）")
    # 缩略图 Piwigo 已经清过；原图比要的尺寸小时它直接给原图，这里再清一遍，出去的图都不带拍摄信息
    return strip_metadata(data), ctype


class Client:
    def __init__(self):
        try:
            env = dict(line.strip().split("=", 1) for line in ENV_FILE.read_text().splitlines() if "=" in line)
            user, password = env["PIWIGO_READER"], env["PIWIGO_READER_PASSWORD"]
        except (OSError, KeyError):
            raise FetchError(f"账号文件 {ENV_FILE} 读不到或不全") from None
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self("pwg.session.login", username=user, password=password)

    def __call__(self, method: str, **params):
        fields = [("method", method)]
        for k, v in params.items():
            fields += [(k + "[]", x) for x in v] if isinstance(v, list) else [(k, v)]
        try:
            with self.opener.open(f"{_base()}/ws.php?format=json", urllib.parse.urlencode(fields).encode(), timeout=120) as r:
                out = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise FetchError(f"{method} → HTTP {e.code}") from None
        except (OSError, ValueError) as e:
            raise FetchError(f"{method} → {e}") from None
        if out.get("stat") != "ok":
            raise FetchError(f"{method} → {out.get('err')} {out.get('message')}")
        return out["result"]


def _epoch(text: str | None) -> int:
    if not text:
        return 0
    return int(datetime.datetime.fromisoformat(text).replace(tzinfo=TIMEZONE).timestamp())


def taken_utc(wall: str | None, offset: str | None) -> str:
    """拍摄地钟点加时区 → UTC 时刻的文字；没有拍摄时间是空串。"""
    if not wall:
        return ""
    at = datetime.datetime.fromisoformat(wall.replace(" ", "T") + (offset or str(cfg(JOB, "default_offset"))))
    return at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _number(text: str) -> float | None:
    """EXIF 里的分数写法（"28/10"）或普通数字。"""
    try:
        top, _, bottom = text.partition("/")
        return float(top) / float(bottom or 1)
    except (ValueError, ZeroDivisionError):
        return None


def _plain_number(x: float) -> str:
    return f"{x:.1f}".removesuffix(".0")


# EXIF 里记成数字的几样 → ExifTool 的英文写法（前端照这个写法换成界面语言，跟 Flickr 的一样）。
_CODES = {
    "ExposureProgram": {1: "Manual", 2: "Program AE", 3: "Aperture-priority AE", 4: "Shutter speed priority AE",
                        5: "Creative (Slow speed)", 6: "Action (High speed)", 7: "Portrait", 8: "Landscape", 9: "Bulb"},
    "MeteringMode": {1: "Average", 2: "Center-weighted average", 3: "Spot", 4: "Multi-spot", 5: "Multi-segment", 6: "Partial"},
    "WhiteBalance": {0: "Auto", 1: "Manual"},
}


def _flash(code: int) -> str:
    """闪光灯的位域：第 0 位闪没闪，第 3、4 位是模式（3 为自动），第 5 位是机身没有闪光灯。"""
    if code & 0x20:
        return "No flash function"
    fired, auto = code & 1, (code >> 3) & 3 == 3
    if auto:
        return "Auto, Fired" if fired else "Auto, Did not fire"
    return "Fired" if fired else "Off, Did not fire"


def _bias(value: float) -> str:
    """曝光补偿：0、+1、-2/3 这样写。"""
    f = Fraction(value).limit_denominator(6)
    return "0" if not f else f"{'+' if f > 0 else '-'}{abs(f)}"


def exif_of(tags: dict) -> dict | None:
    out = {}
    for ours, theirs in (("Make", "Make"), ("Model", "Model"), ("LensModel", "UndefinedTag:0xA434"), ("ISO", "ISOSpeedRatings")):
        if tags.get(theirs):
            out[ours] = tags[theirs].split(" ")[0] if ours == "ISO" else tags[theirs]
    focal, f_number, exposure, equivalent = (_number(tags.get(k, "")) for k in
                                             ("FocalLength", "FNumber", "ExposureTime", "FocalLengthIn35mmFilm"))
    if focal:
        out["FocalLength"] = f"{_plain_number(focal)} mm"
    if equivalent:
        out["FocalLengthIn35mmFormat"] = f"{_plain_number(equivalent)} mm"
    if f_number:
        out["FNumber"] = _plain_number(f_number)
    if exposure:
        out["ExposureTime"] = f"1/{round(1 / exposure)}" if exposure < 0.3 else _plain_number(exposure)
    bias = _number(tags.get("ExposureBiasValue", ""))
    if bias is not None:
        out["ExposureCompensation"] = _bias(bias)
    for key, names in _CODES.items():
        code = _number(tags.get(key, ""))
        if code is not None and int(code) in names:
            out[key] = names[int(code)]
    code = _number(tags.get("Flash", ""))
    if code is not None:
        out["Flash"] = _flash(int(code))
    return {"camera": "", "tags": out} if out else None


def location_of(named: dict | None, latitude, longitude) -> dict | None:
    """有地名的用以前从 Flickr 抓的那份；没有就用 Piwigo 库里的坐标（原图里的 GPS 上传时读进去，Flickr 记的导入时写进去）。"""
    if named and any(named.get(k) for k in ("neighbourhood", "locality", "county", "region", "country")):
        return named
    if latitude in (None, "") or longitude in (None, ""):
        return named
    return {"latitude": round(float(latitude), 6), "longitude": round(float(longitude), 6), "accuracy": 16}


def photo_row(p: dict, details: dict, comments: list[dict]) -> dict:
    """p 是 influencial.site.photos 的一条；details 是 {"exif", "location"}。"""
    sizes, paths = {}, {}
    for alias, kind in SIZES.items():
        d = p["sizes"].get(kind)
        if not d or not d["width"]:
            continue
        # 已经做出来的缩略图给的是缓存文件的路径，缓存清掉就没了；一律走 i.php（有缓存给缓存，没有现做）。
        path = d["path"]
        paths[kind] = "i.php?" + path.removeprefix("_data/i") if path.startswith("_data/i/") else path
        sizes[alias] = {"url": f"piwigo:{kind}", "width": d["width"], "height": d["height"]}
    if p.get("video"):
        paths["video"] = p["video"]
    return {
        "id": str(p["id"]), "title": p["name"], "description": p["comment"].replace("\r\n", "\n"), "media": p.get("media", "photo"),
        "date_taken": taken_utc(p["date_creation"], p.get("taken_offset")), "uploaded_at": _epoch(p["date_available"]), "updated_at": _epoch(p["lastmodified"]),
        "tags": p.get("tags") or [], "sizes": sizes, "exif": details.get("exif"),
        "location": location_of(details.get("location"), p.get("latitude"), p.get("longitude")),
        # 授权协议记在 Piwigo 里；还没记的（以后新传的）按 config.json 的 piwigo.license
        "raw": {"paths": paths, "comments": comments, "details": True, "license": p.get("license") or str(cfg(JOB, "license"))},
    }


def save_photos(conn, rows: list[dict], seen_at: int) -> None:
    cols = ("id", "title", "description", "media", "date_taken", "uploaded_at", "updated_at", "tags", "sizes", "exif",
            "location", "raw")
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols[1:])
    with conn.cursor() as cur:
        cur.executemany(
            f"INSERT INTO piwigo_photos ({', '.join(cols)}, first_seen_at, last_seen_at) VALUES ({', '.join(['%s'] * (len(cols) + 2))})"
            f" ON CONFLICT (id) DO UPDATE SET {updates}, last_seen_at = excluded.last_seen_at",
            [[Jsonb(r[c]) if c in ("tags", "sizes", "exif", "location", "raw") and r[c] is not None else r[c] for c in cols]
             + [seen_at, seen_at] for r in rows])
    conn.commit()


def album_rows(albums: list[dict], members: list[dict], posted: dict[str, int], skip: str) -> list[dict]:
    """直接装着公开照片的相册，按 Piwigo 里的树形顺序；skip 是放「不在任何相册里」照片的那本，不算相册。"""
    inside: dict[str, list[str]] = {}
    for m in members:
        if str(m["image_id"]) in posted:
            inside.setdefault(str(m["category_id"]), []).append(str(m["image_id"]))
    out = []
    for a in sorted(albums, key=_rank):
        aid = str(a["id"])
        photos = inside.get(aid)
        if not photos or aid == skip:
            continue
        cover = str(a.get("representative_picture_id") or "")
        out.append({
            "id": aid, "title": a["name"] or "", "description": a["comment"] or "", "position": len(out),
            "primary_photo": cover if cover in photos else photos[0], "photo_count": len(photos),
            # 相册卡片上标的是里面照片最晚的发布时间；创建时间用记下的那个，没记的用照片最早的发布时间。
            "created_at": _epoch(a.get("created")) or min(posted[p] for p in photos), "updated_at": max(posted[p] for p in photos), "photos": photos,
        })
    return out


def _rank(a: dict) -> list[int]:
    return [int(x) for x in str(a["global_rank"] or a["id"]).split(".")]


def collection_list(albums: list[dict], shown: set[str], also: list[dict]) -> list[dict]:
    """合集（下面直接或间接有网站上相册的上层相册），按 Piwigo 里的树形顺序。shown 是网站上的相册号。
    albums 是直接放在里面的相册；also 是上层在别处、同时也算在这个合集里的相册（Piwigo 一本相册只能有一个上层）。"""
    order = sorted(albums, key=_rank)
    extra: dict[str, list[str]] = {}
    for x in also:
        if str(x["album_id"]) in shown:
            extra.setdefault(str(x["collection_id"]), []).append(str(x["album_id"]))
    children: dict[str, list[str]] = {}
    for a in order:
        if a.get("id_uppercat"):
            children.setdefault(str(a["id_uppercat"]), []).append(str(a["id"]))
    found: dict[str, bool] = {}

    def holds(cid: str) -> bool:
        if cid not in found:
            found[cid] = cid in extra or any(c in shown or holds(c) for c in children.get(cid, []))
        return found[cid]

    return [{
        "id": (cid := str(a["id"])), "title": a["name"] or "", "description": a["comment"] or "",
        "parent": str(a["id_uppercat"]) if a.get("id_uppercat") else None,
        "albums": [c for c in children.get(cid, []) if c in shown], "also": extra.get(cid, []),
    } for a in order if holds(str(a["id"]))]


def save_albums(conn, rows: list[dict], seen_at: int) -> None:
    cols = ("id", "title", "description", "position", "primary_photo", "photo_count", "created_at", "updated_at", "photos")
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols[1:])
    with conn.cursor() as cur:
        cur.executemany(
            f"INSERT INTO piwigo_albums ({', '.join(cols)}, owner, video_count, raw, first_seen_at, last_seen_at)"
            f" VALUES ({', '.join(['%s'] * len(cols))}, '', 0, '{{}}', %s, %s)"
            f" ON CONFLICT (id) DO UPDATE SET {updates}, last_seen_at = excluded.last_seen_at",
            [[Jsonb(r[c]) if c == "photos" else r[c] for c in cols] + [seen_at, seen_at] for r in rows])
    conn.commit()


def _details(conn, client: Client, ids: list[int]) -> dict[str, dict]:
    """新照片的相机参数和地点名：参数读原图；地点名用以前从 Flickr 抓过的（导入的照片）。"""
    out = {}
    for i in range(0, len(ids), 100):
        found = client("influencial.site.exif", image_id=ids[i:i + 100])["images"]
        flickr = [f["flickr_id"] for f in found if f["flickr_id"]]
        places = {r["id"]: r["location"] for r in conn.execute(
            "SELECT id, location FROM flickr_photos WHERE id = ANY(%s) AND location IS NOT NULL", (flickr,)).fetchall()}
        for f in found:
            out[str(f["id"])] = {"exif": exif_of(dict(f["tags"] or {})), "location": places.get(f["flickr_id"])}
    return out


# 页面上用到的几档（大图的 srcset 和小方图）。Piwigo 要到第一次有人要时才现做，一档要几秒，页面等不及。
THUMBS = ("xxlarge", "xlarge", "large", "medium", "small", "xsmall", "square")


def make_thumbs(photos: list[dict]) -> None:
    """新传的照片先把缩略图做出来：一张一张地做（Piwigo 那台机器经不起满载），一轮最多 config.json 的 piwigo.thumbs_per_run 张，
    剩下的下一轮接着。做过的 Piwigo 给的是缓存文件的路径，没做的是 i.php。做不出来只记日志，不算同步失败。"""
    todo = []
    for p in photos:
        paths = [d["path"] for k in THUMBS if (d := p["sizes"].get(k)) and d["path"].startswith("i.php")]
        if paths:
            todo.append((p["id"], list(dict.fromkeys(paths))))
    made, failed = 0, 0
    for pid, paths in todo[:int(cfg(JOB, "thumbs_per_run"))]:
        try:
            for path in paths:
                image(path)
            made, failed = made + 1, 0
        except FetchError as e:
            log(f"{JOB}: 照片 {pid} 的缩略图没做出来：{e}")
            failed += 1
            if failed == 3:
                break
    if todo:
        log(f"{JOB}: 缩略图做了 {made} 张，还剩 {len(todo) - made} 张")


def run(conn) -> int | None:
    started = now()
    try:
        client = Client()
        photos, offset = [], 0
        while True:
            part = client("influencial.site.photos", offset=offset, limit=PAGE)["photos"]
            photos += part
            offset += PAGE
            if len(part) < PAGE:
                break
        tree = client("influencial.site.albums")
        known = {r["id"]: {"exif": r["exif"], "location": r["location"]} for r in conn.execute(
            "SELECT id, exif, location FROM piwigo_photos WHERE raw ? 'details'").fetchall()}
        conn.commit()
        known.update(_details(conn, client, [p["id"] for p in photos if str(p["id"]) not in known]))
        comments: dict[str, list[dict]] = {}
        for c in tree["comments"]:
            comments.setdefault(str(c["image_id"]), []).append(
                {"at": _epoch(c["date"]), "author": c["author"] or "", "content": c["content"] or ""})
        rows = [photo_row(p, known.get(str(p["id"]), {}), comments.get(str(p["id"]), [])) for p in photos]
        save_photos(conn, rows, started)
        kv_set(conn, "piwigo:last_full_list_at", started)
        posted = {r["id"]: r["uploaded_at"] for r in rows}
        albums = album_rows(tree["albums"], tree["members"], posted, str(cfg(JOB, "no_album") or ""))
        save_albums(conn, albums, started)
        collections = collection_list(tree["albums"], {a["id"] for a in albums}, tree.get("also") or [])
        kv_set(conn, "piwigo:collections", json.dumps(collections, ensure_ascii=False))
        kv_set(conn, "piwigo:albums_last_full_list_at", started)
    except FetchError as e:
        log(f"{JOB}: {e}")
        set_status(conn, JOB, "error", f"同步失败：{e}")
        return RETRY
    message = f"公开照片 {len(rows)} 张，相册 {len(albums)} 本，合集 {len(collections)} 个，评论 {sum(len(v) for v in comments.values())} 条"
    log(f"{JOB}: [ok] {message}")
    set_status(conn, JOB, "ok", message)
    make_thumbs(photos)
    return None
