"""Flickr 照片的拍摄参数（EXIF）和地点名，前端照片页的「照片参数」用。

一张照片要一两次接口：`flickr.photos.getExif`，照片列表里有经纬度的再加 `flickr.photos.geo.getLocation`（地点名）；
列表里还没有经纬度这个字段的（列表加上它之前存的）也问一次地点。
六千多张一次取不完，所以单独一个任务，按 config.json 的 flickr_details 定的间隔一轮取 per_run 张，新上传的先取；
Flickr 的上限是一个 key 一小时 3600 次。
只取一次（所有者定的）：EXIF 只在照片文件换了（Flickr 的 secret 变了）时重取，地点只在经纬度变了时重取；改标题、标签、
有人评论都不重取。取完以后每一轮只在本地比对，没有新照片、没有换文件或改地点的，一次接口都不调。
所有者在 Flickr 上把 EXIF 设成不公开的、照片没有地点的，接口回错误码，记成空的、不再取；网络出错就停在这里，下一轮接着取。
存的是 Flickr 给的原样文本（ExifTool 的写法，如 Aperture-priority AE），换成中文、拼成人看的样子是前端的事（fe/src/lib/exif.ts）。
"""

import json
import time

import flickr
import creds
from common import cfg, log, now
from store import kv_get, set_status

JOB = "flickr_details"
# 记成「没有」、不再取的错误码：1 照片找不到；2 没权限看 EXIF（所有者设成不公开），或者这张没有地点。
NONE_CODES = {1, 2}
# 每个字段最多存多长：正常的拍摄参数都很短，过长的多半是厂商私有的一大段数据，不存。
MAX_VALUE = 200
# 同一个字段几组里都有时，先认标准 EXIF 的两组，厂商私有的（MakerNotes 之类）排后面。
PREFERRED = ("IFD0", "ExifIFD")
# 地点名从小到大：街区、城市、县、省、国家。
PLACES = ("neighbourhood", "locality", "county", "region", "country")
# 没有地点记成的经纬度。
ZERO = [0.0, 0.0]


def every() -> int:
    return cfg(JOB, "every_seconds")


def parse_exif(d: dict | None) -> dict:
    """{"camera": Flickr 认出的相机名, "tags": {字段名: 原样文本}}；取不到（不公开）就是两样都空。"""
    p = (d or {}).get("photo") or {}
    tags: dict[str, str] = {}
    rank: dict[str, int] = {}
    for e in p.get("exif") or []:
        tag = str(e.get("tag") or "")
        value = str(flickr._text(e.get("raw"))).strip()
        if not tag or not value or len(value) > MAX_VALUE:
            continue
        r = 0 if e.get("tagspace") in PREFERRED else 1
        if tag not in tags or r < rank[tag]:
            tags[tag], rank[tag] = value, r
    return {"camera": str(p.get("camera") or "").strip(), "tags": tags}


def parse_location(d: dict | None) -> dict | None:
    """经纬度、精度（Flickr 的 1–16，越大越准）和各级地点名（Flickr 给的英文名）；没有地点是 None。"""
    loc = ((d or {}).get("photo") or {}).get("location") or {}
    try:
        out = {"latitude": float(loc["latitude"]), "longitude": float(loc["longitude"]), "accuracy": int(loc.get("accuracy") or 0)}
    except (KeyError, TypeError, ValueError):
        return None
    for k in PLACES:
        name = str(flickr._text(loc.get(k))).strip()
        if name:
            out[k] = name
    return out


def _coords(r: dict) -> list[float] | None:
    """照片列表给的经纬度（没有地点是 0, 0）；列表还没带这个字段是 None。"""
    try:
        return None if r["latitude"] is None else [float(r["latitude"]), float(r["longitude"])]
    except (TypeError, ValueError):
        return None


def _same(a, b) -> bool:
    return bool(a) and bool(b) and len(a) == 2 and len(b) == 2 and all(abs(float(x) - float(y)) < 1e-6 for x, y in zip(a, b))


def todo(r: dict) -> tuple[bool, bool]:
    """这张要不要取 EXIF、要不要取地点：EXIF 看取的时候的文件（secret）还是不是现在这个，地点看经纬度变没变；
    列表还没带经纬度的，没取过地点就取一次。"""
    coords = _coords(r)
    need_location = r["location_for"] is None if coords is None else not _same(r["location_for"], coords)
    return r["exif_for"] != (r["secret"] or ""), need_location


def _call_or_none(key: str, method: str, photo_id: str) -> dict | None:
    try:
        return flickr._call(key, method, photo_id=photo_id)
    except flickr.FetchError as e:
        if e.code in NONE_CODES:
            return None
        raise


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"{JOB}: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    key = creds.get("FLICKR_API_KEY")
    if not key:
        _report(conn, "no_secret", "还没有 Flickr 的 API key：要所有者在后台「凭据」里填")
        return flickr.RETRY
    since = int(kv_get(conn, "flickr:last_full_list_at", "0"))
    # 六千多行在本地比对一遍，不调接口。
    rows = conn.execute("SELECT id, raw->>'secret' AS secret, raw->>'latitude' AS latitude, raw->>'longitude' AS longitude,"
                        " exif_for, location_for FROM flickr_photos WHERE last_seen_at >= %s ORDER BY uploaded_at DESC, id DESC",
                        (since,)).fetchall()
    pending = [(r, *todo(r)) for r in rows]
    pending = [p for p in pending if p[1] or p[2]]
    got, error = 0, None
    try:
        for r, need_exif, need_location in pending[:int(cfg(JOB, "per_run"))]:
            sets, values = [], []
            if need_exif:
                exif = parse_exif(_call_or_none(key, "flickr.photos.getExif", r["id"]))
                sets += ["exif = %s", "exif_for = %s"]
                values += [json.dumps(exif, ensure_ascii=False), r["secret"] or ""]
            if need_location:
                coords = _coords(r)
                location = None
                # 列表说这张没有地点，不用问。
                if not _same(coords, ZERO):
                    if need_exif:
                        time.sleep(flickr.PAUSE)
                    location = parse_location(_call_or_none(key, "flickr.photos.geo.getLocation", r["id"]))
                # 记列表给的经纬度（下一轮拿它比对）；列表还没带的，记接口给的。
                done_for = coords or ([location["latitude"], location["longitude"]] if location else ZERO)
                sets += ["location = %s", "location_for = %s"]
                values += [json.dumps(location, ensure_ascii=False) if location else None, json.dumps(done_for)]
            conn.execute(f"UPDATE flickr_photos SET {', '.join(sets)}, details_at = %s WHERE id = %s", (*values, now(), r["id"]))
            conn.commit()
            got += 1
            time.sleep(flickr.PAUSE)
    except flickr.AuthError as e:
        _report(conn, "auth_invalid", f"API key 被拒（{e}）：要所有者在 flickr.com/services/apps 看一眼、在后台「凭据」里填")
        return flickr.RETRY
    except flickr.FetchError as e:
        error = str(e)
    done = conn.execute("SELECT count(*) AS n FROM flickr_photos WHERE last_seen_at >= %s AND exif_for IS NOT NULL",
                        (since,)).fetchone()["n"]
    left = len(pending) - got
    message = f"照片参数已取 {done} 张，还差 {left} 张（本轮 {got} 张）"
    if error:
        _report(conn, "error", f"{message}；{error}", done=done, pending=left)
        return flickr.RETRY
    _report(conn, "ok", message, done=done, pending=left)
    return None
