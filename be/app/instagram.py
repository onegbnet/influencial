"""Instagram：所有者账号发的帖子（图片、视频、轮播），前端「影像」栏用。

账号要是创作者或商家账号，用官方接口，认两种令牌（看前缀，`IG` 开头是前一种）：
- 「Instagram 登录」的长期用户令牌（graph.instagram.com）：所有者在 Meta 开发者后台的应用里点「Generate token」生成，
  由 instagram_login.py 每天刷新（有效期 60 天，满 24 小时就能免登录刷新）；
- Meta 商务后台里**系统用户**的令牌（graph.facebook.com，`EAA` 开头，所有者 2026-11-24 手里只有这种）：系统用户名下分配了 Instagram 账号，
  用 `me/assigned_instagram_accounts` 找到账号号再读它的 `media`；这种令牌不能自动刷新，到期日由生成时选的有效期定。
自己的账号用标准权限，不用过 App Review。令牌不进日志和状态。
每轮：账号的 media 从头翻到尾（一页 50 条，轮播帖带 children），存元数据；再把还没有的图下载下来存进 instagram_files
（接口给的图地址会过期，只有存下来才一直看得到；视频只存封面，视频本身不存）。
没了的靠 last_seen_at 判断，不删行；列表有一页没拿到就整轮作废，不拿半份列表判断谁没了。图下不下来不影响已存的元数据，
这一轮记 error、一小时后重试。
"""

import calendar
import json
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request

import creds
from common import cfg, log, now, user_agent
from store import kv_set, set_status

JOB = "instagram"
API = "https://graph.instagram.com/"
FB_API = "https://graph.facebook.com/"
LIMIT = 8 << 20
MAX_IMAGE = 20 << 20
PAUSE = 0.5
RETRY = 3600
PER_PAGE = 50
MAX_PAGES = 200
FIELDS = ("id,caption,media_type,media_url,thumbnail_url,permalink,timestamp,"
          "children{id,media_type,media_url,thumbnail_url}")
# 令牌不对、过期、被撤销：OAuthException，错误码 190。
BAD_TOKEN_CODES = {190}
SHORTCODE = re.compile(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)")


class FetchError(Exception):
    pass


class AuthError(Exception):
    pass


def every() -> int:
    return cfg(JOB, "every_seconds")


def get_json(url: str) -> dict:
    """GET 一个接口地址（令牌在地址里）。错误信息里不带地址，免得把令牌带进日志。"""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": user_agent(), "Accept": "application/json"}), timeout=60) as resp:
            data = resp.read(LIMIT + 1)
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read(LIMIT)).get("error") or {}
        except ValueError:
            err = {}
        if err.get("code") in BAD_TOKEN_CODES or (e.code == 401):
            raise AuthError(f"HTTP {e.code} code {err.get('code')}：{err.get('message') or ''}")
        raise FetchError(f"HTTP {e.code} code {err.get('code')}：{err.get('message') or ''}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"连不上（{getattr(e, 'reason', e)}）")
    if len(data) > LIMIT:
        raise FetchError(f"回得太大（超过 {LIMIT} 字节）")
    try:
        d = json.loads(data)
    except ValueError as e:
        raise FetchError(f"不是 JSON（{e}）")
    if not isinstance(d, dict):
        raise FetchError("回的不是对象")
    return d


def uses_instagram_login(token: str) -> bool:
    """「Instagram 登录」的令牌以 IG 开头；其余（商务后台系统用户、Facebook 登录）走 graph.facebook.com。"""
    return token.startswith("IG")


def _call(token: str, path: str, **params) -> dict:
    base = API if uses_instagram_login(token) else FB_API
    return get_json(base + path + "?" + urllib.parse.urlencode({**params, "access_token": token}))


def account(token: str) -> tuple[str, str]:
    """令牌对应的 Instagram 账号：(读 media 用的账号号, 用户名)。
    Instagram 登录的令牌就是 me；其余先看系统用户分配的账号，再看 Facebook 主页上连着的账号。
    不止一个时用 config.json 的 instagram.username 挑，没配就报错，不替所有者猜。"""
    if uses_instagram_login(token):
        me = _call(token, "me", fields="user_id,username")
        return "me", str(me.get("username") or me.get("user_id") or "")
    found = (_call(token, "me/assigned_instagram_accounts", fields="id,username").get("data") or [])
    if not found:
        for page in _call(token, "me/accounts", fields="instagram_business_account{id,username}", limit=50).get("data") or []:
            if page.get("instagram_business_account"):
                found.append(page["instagram_business_account"])
    found = [a for a in found if isinstance(a, dict) and a.get("id")]
    want = str(cfg(JOB, "username") or "").strip().lstrip("@").lower()
    if want:
        found = [a for a in found if str(a.get("username") or "").lower() == want]
    if not found:
        raise FetchError("令牌名下没有找到 Instagram 账号" + (f" @{want}" if want else "")
                         + "：系统用户要在商务后台里分配这个账号（至少「查看」权限）")
    if len(found) > 1:
        raise FetchError("令牌名下有多个 Instagram 账号（" + "、".join("@" + str(a.get("username")) for a in found)
                         + "）：在 config.json 的 instagram.username 里写要用哪一个")
    return found[0]["id"], str(found[0].get("username") or "")


def _unix(s: str) -> int:
    """接口给的 2024-03-19T12:34:56+0000（UTC 偏移不带冒号）。"""
    try:
        return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def shortcode(permalink: str) -> str:
    m = SHORTCODE.search(permalink or "")
    return m.group(1) if m else ""


def _slim(item: dict) -> dict:
    """存的原样条目去掉会过期的图地址。"""
    out = {k: v for k, v in item.items() if k not in ("media_url", "thumbnail_url", "children")}
    if isinstance(item.get("children"), dict):
        out["children"] = [{k: v for k, v in c.items() if k not in ("media_url", "thumbnail_url")}
                           for c in item["children"].get("data") or []]
    return out


def fetch_media(token: str) -> list[dict]:
    """全部帖子，每条是接口给的原样条目；翻页中断就抛 FetchError。"""
    out: list[dict] = []
    owner, _ = account(token)
    d = _call(token, f"{owner}/media", fields=FIELDS, limit=PER_PAGE)
    for _ in range(MAX_PAGES):
        out += [x for x in d.get("data") or [] if isinstance(x, dict) and x.get("id")]
        nxt = (d.get("paging") or {}).get("next")
        if not nxt:
            return out
        time.sleep(PAUSE)
        d = get_json(nxt)
    raise FetchError(f"列表翻了 {MAX_PAGES} 页还没完")


def image_url(item: dict) -> str:
    """一张图在接口里的地址：图片是 media_url，视频没有图只有 thumbnail_url。"""
    if item.get("media_type") == "VIDEO":
        return item.get("thumbnail_url") or ""
    return item.get("media_url") or ""


def save_media(conn, items: list[dict], seen_at: int) -> list[tuple[str, str]]:
    """存元数据，返回要下载的图 [(媒体号, 地址)]：帖子自己的、轮播里每一张的，库里还没有的。"""
    todo: list[tuple[str, str]] = []
    have = {r["id"] for r in conn.execute("SELECT id FROM instagram_files").fetchall()}
    for it in items:
        kids = [c for c in (it.get("children") or {}).get("data") or [] if isinstance(c, dict) and c.get("id")]
        sc = shortcode(it.get("permalink") or "")
        if not sc:
            log(f"instagram: 帖子 {it['id']} 的地址认不出 shortcode，跳过")
            continue
        conn.execute(
            "INSERT INTO instagram_media (id, shortcode, media, caption, permalink, posted_at, children, raw, first_seen_at, last_seen_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET shortcode = excluded.shortcode, media = excluded.media, caption = excluded.caption,"
            " permalink = excluded.permalink, posted_at = excluded.posted_at, children = excluded.children, raw = excluded.raw,"
            " last_seen_at = excluded.last_seen_at",
            (it["id"], sc, it.get("media_type") or "IMAGE", it.get("caption") or "", it.get("permalink") or "",
             _unix(it.get("timestamp") or ""), json.dumps([{"id": c["id"], "media": c.get("media_type") or "IMAGE"} for c in kids]),
             json.dumps(_slim(it), ensure_ascii=False), seen_at, seen_at))
        for who in [it] + kids:
            url = image_url(who)
            if url and who["id"] not in have:
                todo.append((who["id"], url))
                have.add(who["id"])
    conn.commit()
    return todo


def image_size(data: bytes) -> tuple[str, int | None, int | None]:
    """(类型, 宽, 高)：认得 JPEG、PNG、WebP（简单的 VP8/VP8L/VP8X 帧头），认不出尺寸的宽高是 None，类型认不出就当 JPEG。"""
    if data.startswith(b"\xff\xd8"):
        from douban import jpeg_size
        size = jpeg_size(data)
        return "image/jpeg", *(size or (None, None))
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return "image/png", w or None, h or None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        kind = data[12:16]
        try:
            if kind == b"VP8X":
                return "image/webp", 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
            if kind == b"VP8 ":
                w, h = struct.unpack("<HH", data[26:30])
                return "image/webp", w & 0x3FFF, h & 0x3FFF
            if kind == b"VP8L":
                b = int.from_bytes(data[21:25], "little")
                return "image/webp", (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
        except (struct.error, ValueError):
            pass
        return "image/webp", None, None
    return "image/jpeg", None, None


def download(url: str) -> bytes:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": user_agent()}), timeout=60) as resp:
            data = resp.read(MAX_IMAGE + 1)
    except urllib.error.HTTPError as e:
        raise FetchError(f"图 HTTP {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"图连不上（{getattr(e, 'reason', e)}）")
    if len(data) > MAX_IMAGE:
        raise FetchError(f"图超过 {MAX_IMAGE} 字节")
    return data


def fetch_images(conn, todo: list[tuple[str, str]]) -> tuple[int, str]:
    """下载还没有的图，返回下了几张和一句附注。"""
    got, errors = 0, []
    for fid, url in todo:
        try:
            data = download(url)
        except FetchError as e:
            errors.append(str(e))
            continue
        mime, w, h = image_size(data)
        conn.execute("INSERT INTO instagram_files (id, mime, data, width, height, fetched_at) VALUES (%s, %s, %s, %s, %s, %s)"
                     " ON CONFLICT (id) DO UPDATE SET mime = excluded.mime, data = excluded.data, width = excluded.width,"
                     " height = excluded.height, fetched_at = excluded.fetched_at", (fid, mime, data, w, h, now()))
        conn.commit()
        got += 1
        time.sleep(PAUSE)
    return got, (f"；{len(errors)} 张图没下成，如 {errors[0]}" if errors else "")


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"instagram: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    token = creds.get("INSTAGRAM_ACCESS_TOKEN")
    if not token:
        _report(conn, "no_secret", "还没有 Instagram 的令牌：要所有者在 Meta 开发者后台生成、在后台「凭据」里填")
        return RETRY
    started = now()
    try:
        items = fetch_media(token)
    except AuthError as e:
        _report(conn, "auth_invalid", f"Instagram 令牌被拒（{e}）：要所有者在 Meta 开发者后台重新生成、在后台「凭据」里填")
        return RETRY
    except FetchError as e:
        _report(conn, "error", f"取帖子列表失败：{e}")
        return RETRY
    todo = save_media(conn, items, started)
    kv_set(conn, "instagram:last_full_list_at", started)
    got, note = fetch_images(conn, todo)
    if note:
        _report(conn, "error", f"帖子 {len(items)} 条，新下了 {got} 张图{note}", posts=len(items))
        return RETRY
    _report(conn, "ok", f"帖子 {len(items)} 条，新下了 {got} 张图", posts=len(items))
    return None
