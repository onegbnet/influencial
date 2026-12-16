"""YouTube：所有者频道（config.json 的 youtube.channel）的全部视频，跟 B站视频配对后按地区切换（大陆看 B站、境外看 YouTube，
所有者定的；配对是所有者在后台手工配的对照表，存在各站点的库里，见 api.py 的 video_pairs）。

用官方的 YouTube Data API v3，只要 API key（公开内容不用 OAuth，没有登录态要保活）。key 由所有者在后台「凭据」里填
（creds.py；没填时用 凭证文件里的 YOUTUBE_API_KEY）。每轮：频道的「上传」播放列表（channels.list 的 contentDetails.relatedPlaylists.uploads）
翻完，再按 50 个一批用 videos.list 取标题、简介、时长、缩略图、公开状态。只存公开的。一轮用额度几十点，每天免费 1 万点。
没了的靠 last_seen_at 判断，不删行；列表有一页没拿到就整轮作废，不拿半份列表判断谁没了。
"""

import calendar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import creds
from common import cfg, log, now
from store import kv_set, set_status

JOB = "youtube"
API = "https://www.googleapis.com/youtube/v3/"
LIMIT = 8 << 20
PAUSE = 0.5
RETRY = 3600
PER_PAGE = 50
MAX_PAGES = 200
# key 不对、没开 YouTube Data API、被停用：400 keyInvalid、403 accessNotConfigured / forbidden。
BAD_KEY_REASONS = {"keyInvalid", "accessNotConfigured", "forbidden", "API_KEY_INVALID", "ipRefererBlocked"}
# 缩略图挑最大的一档（maxres 1280×720 不是每个视频都有，往下退）。
THUMB_ORDER = ("maxres", "standard", "high", "medium", "default")


class FetchError(Exception):
    pass


class AuthError(Exception):
    pass


def every() -> int:
    return cfg(JOB, "every_seconds")


def _call(key: str, method: str, **params) -> dict:
    url = API + method + "?" + urllib.parse.urlencode({**params, "key": key})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=60) as resp:
            data = resp.read(LIMIT + 1)
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read(LIMIT)).get("error") or {}
        except ValueError:
            err = {}
        reasons = {x.get("reason") for x in err.get("errors") or []} | {d.get("reason") for d in err.get("details") or []}
        if reasons & BAD_KEY_REASONS:
            raise AuthError(f"HTTP {e.code}：{err.get('message') or method}")
        raise FetchError(f"HTTP {e.code}：{method}（{err.get('message') or ''}）")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"连不上：{method}（{e}）")
    if len(data) > LIMIT:
        raise FetchError(f"超过 {LIMIT} 字节：{method}")
    try:
        return json.loads(data)
    except ValueError as e:
        raise FetchError(f"不是 JSON：{method}（{e}）")


def duration_seconds(iso: str) -> int:
    """ISO 8601 的时长（PT1H2M3S、P1DT2H）换成秒；直播还在进行的是 P0D。"""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def _unix(iso: str) -> int:
    """接口给的是 UTC 的 2024-03-19T12:34:56Z。"""
    try:
        return calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def uploads_playlist(key: str, channel: str) -> str:
    """频道的「上传」播放列表号。channel 可以是 UC 开头的频道号，也可以是 @名字。"""
    params = {"part": "contentDetails"}
    if channel.startswith("@"):
        params["forHandle"] = channel
    else:
        params["id"] = channel
    items = _call(key, "channels", **params).get("items") or []
    try:
        return items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    except (IndexError, KeyError, TypeError):
        raise FetchError(f"找不到频道 {channel}")


def fetch_videos(key: str, channel: str) -> list[dict]:
    playlist = uploads_playlist(key, channel)
    ids: list[str] = []
    token = ""
    for _ in range(MAX_PAGES):
        d = _call(key, "playlistItems", part="contentDetails", playlistId=playlist, maxResults=PER_PAGE,
                  **({"pageToken": token} if token else {}))
        try:
            ids += [it["contentDetails"]["videoId"] for it in d.get("items") or []]
        except (KeyError, TypeError) as e:
            raise FetchError(f"上传列表认不出来：{e!r}")
        token = d.get("nextPageToken") or ""
        if not token:
            break
        time.sleep(PAUSE)
    else:
        raise FetchError(f"上传列表翻了 {MAX_PAGES} 页还没完")
    out: list[dict] = []
    for i in range(0, len(ids), PER_PAGE):
        d = _call(key, "videos", part="snippet,contentDetails,status", id=",".join(ids[i:i + PER_PAGE]), maxResults=PER_PAGE)
        for v in d.get("items") or []:
            # 不公开的（私享、未列出、待发布）不进来；未列出的有链接也能看，但所有者没公开就不往页面上放。
            if (v.get("status") or {}).get("privacyStatus") != "public":
                continue
            sn = v.get("snippet") or {}
            thumbs = sn.get("thumbnails") or {}
            thumb = next((thumbs[k] for k in THUMB_ORDER if k in thumbs), {})
            out.append({
                "id": v["id"], "title": sn.get("title") or "", "description": sn.get("description") or "",
                "thumbnail": thumb.get("url") or "", "thumbnail_width": int(thumb.get("width") or 0),
                "thumbnail_height": int(thumb.get("height") or 0),
                "duration": duration_seconds((v.get("contentDetails") or {}).get("duration") or ""),
                "published_at": _unix(sn.get("publishedAt") or ""), "raw": v,
            })
        time.sleep(PAUSE)
    return out


def save_videos(conn, videos: list[dict], seen_at: int) -> None:
    for v in videos:
        conn.execute(
            "INSERT INTO youtube_videos (id, title, description, thumbnail, thumbnail_width, thumbnail_height, duration,"
            " published_at, raw, first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET title = excluded.title, description = excluded.description,"
            " thumbnail = excluded.thumbnail, thumbnail_width = excluded.thumbnail_width, thumbnail_height = excluded.thumbnail_height,"
            " duration = excluded.duration, published_at = excluded.published_at, raw = excluded.raw, last_seen_at = excluded.last_seen_at",
            (v["id"], v["title"], v["description"], v["thumbnail"], v["thumbnail_width"], v["thumbnail_height"], v["duration"],
             v["published_at"], json.dumps(v["raw"], ensure_ascii=False), seen_at, seen_at),
        )
    conn.commit()


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"youtube: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    channel = str(cfg(JOB, "channel") or "").strip()
    if not channel:
        _report(conn, "error", "还不知道所有者的 YouTube 频道：填 config.json 的 youtube.channel（UC 开头的频道号或 @名字）")
        return RETRY
    key = creds.get("YOUTUBE_API_KEY")
    if not key:
        _report(conn, "no_secret", "还没有 YouTube 的 API key：要所有者在 Google Cloud 开一个 YouTube Data API v3 的 key、在后台「凭据」里填")
        return RETRY
    started = now()
    try:
        videos = fetch_videos(key, channel)
    except AuthError as e:
        _report(conn, "auth_invalid", f"API key 被拒（{e}）：要所有者在 Google Cloud 看一眼、在后台「凭据」里填")
        return RETRY
    except FetchError as e:
        _report(conn, "error", f"取视频列表失败：{e}")
        return RETRY
    save_videos(conn, videos, started)
    kv_set(conn, "youtube:last_full_list_at", started)
    _report(conn, "ok", f"公开视频 {len(videos)} 个", videos=len(videos))
    return None
