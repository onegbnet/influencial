"""各平台抓进来的内容写成条目（spec 第 4 节）。一个平台一个函数 `(conn, sconn) -> [条目]`，给出这个平台现在还在、
这个站点能用的全部条目；挑哪些、怎么排，是选取（selection.py）的事。

平台号是「平台.内容类型」（`github.repo`）。条目的 `url` 是站内地址：本站的页面，或经跳转页 /to/… 去站外。
图的地址也是站内的（本站的图片代理 /img/…、裸图 /image/…），跟前端 fe/src/lib/backend.ts 里拼法一样。
文字照平台给的原样放（微博是 m.weibo.cn 的 HTML，摘要里有 [图片] 这类占位词），显示前怎么洗是渲染器的事。

只读数据源库、跟站点无关的平台，整份条目在进程里留着（数据几小时才抓一次）：过了 CACHE_SECONDS 先照旧用、另开一个线程去换新的，
请求不用等（照片几千张，整份重取要一两秒）；进程刚起来还没有的才当场取。用到站点库的（后台勾选、填的东西）每次现读，
所有者在后台改了马上就能看到。挑选每次现做，跟缓存无关。
"""

import hashlib
import re
import threading
import time

import store
from common import cfg, log
from vocab import item_id, iso, to_link

CACHE_SECONDS = 60
_cache: dict[str, tuple[float, list[dict]]] = {}
_refreshing: set[str] = set()
_lock = threading.Lock()

NOT_CN = {"deny": ["CN"]}


def _api():
    # api.py 里有各平台现成的取数函数；它也 import 这个模块，所以用到时再取。
    import api
    return api


def _image(url: str, width, height, default: tuple[int, int]) -> dict:
    return {"type": "Image", "url": url, "width": width or default[0], "height": height or default[1]}


# ---- 思想 ----

def weibo_quotes(conn, sconn) -> list[dict]:
    """所有者在微博上挑出的语录。正文是 m.weibo.cn 的原始 HTML。"""
    rows = conn.execute("SELECT id, text, created_at FROM weibo_posts WHERE is_quote ORDER BY created_at DESC").fetchall()
    return [{"id": item_id("weibo.quote", r["id"]), "type": "Note", "platform": "weibo.quote", "url": to_link("weibo", r["id"]),
             "content": r["text"], "published": iso(r["created_at"])} for r in rows]


def zhihu_excerpts(conn, sconn) -> list[dict]:
    """所有者在后台从知乎回答里摘的段落（这个站点存的），只给现在能放的。`content` 是原文里那一段的纯文字，段落之间是换行；
    `isPartOf` 是那篇回答（动态栏知乎那一格据此不放选进思想的回答）。"""
    out = []
    for t in _api()._thought_items(conn, sconn):
        if t["state"] != "ok":
            continue
        part = "full" if t["full"] else hashlib.sha256(t["text"].encode()).hexdigest()[:12]
        out.append({"id": item_id("zhihu.excerpt", f"{t['answer']}-{part}"), "type": ["Note", "schema:Quotation"],
                    "platform": "zhihu.excerpt", "url": to_link("zhihu", "answer", t["answer"]), "mediaType": "text/plain",
                    "content": t["text"], "published": t["created_at"], "name": t["title"],
                    "isPartOf": item_id("zhihu.answer", t["answer"])})
    return out


# ---- 动态 ----

def zhihu_answers(conn, sconn) -> list[dict]:
    """知乎回答（现在还在的）。热度是 config.json 的 zhihu.hot_weights 加权的「最火」分数。"""
    api = _api()
    rows = conn.execute(
        f"SELECT id, title, summary, created_at, {api.hot_score()} AS heat FROM zhihu_contents"
        " WHERE content_type = 'answer' AND last_seen_at >= %s ORDER BY created_at DESC, id DESC", (api._gone_before(conn),)).fetchall()
    out = []
    for r in rows:
        token = r["id"].split(":", 1)[1]
        out.append({"id": item_id("zhihu.answer", token), "type": "Note", "platform": "zhihu.answer",
                    "url": to_link("zhihu", "answer", token), "name": r["title"], "summary": r["summary"],
                    "published": iso(r["created_at"]), "heat": api._num(r["heat"])})
    return out


def douban_reviews(conn, sconn) -> list[dict]:
    """所有者的豆瓣评论（书评、影评、乐评，`category` 是 book / movie / music），`itemReviewed` 是评的那本书、那部片子。"""
    api = _api()
    rows = conn.execute(f"SELECT {api.REVIEW_COLS} FROM douban_reviews WHERE last_seen_at >= %s ORDER BY created_at DESC, id DESC",
                        (api._reviews_since(conn),)).fetchall()
    return [{"id": item_id("douban.review", r["id"]), "type": ["Article", "schema:Review"], "platform": "douban.review",
             "url": to_link("douban", "review", r["id"]), "name": r["title"], "summary": r["summary"],
             "published": iso(r["created_at"]), "category": r["kind"],
             "itemReviewed": {"name": r["subject_title"], "category": r["kind"]}} for r in rows]


def wordpress_posts(conn, sconn) -> list[dict]:
    """所有者 WordPress 里这个站点勾选了的、进「动态」栏的站点（wordpress.feed_sites）的文章，点进本站的文章页。
    `context` 是文章所在的站点，`category` 是文章的分类名。"""
    import inhouse_api
    out = []
    for p in inhouse_api.wp_posts(conn, sconn, {"feed": ["1"]})["items"]:
        out.append({"id": item_id("wordpress.post", f"{p['site']}/{p['id']}"), "type": "Article", "platform": "wordpress.post",
                    "url": f"/{p['site']}/{p['id']}", "name": p["title"], "summary": p["excerpt"], "published": p["published_at"],
                    "updated": p["modified_at"], "category": p["categories"],
                    "context": {"type": "Collection", "id": f"/{p['site']}", "name": p["site_name"]}})
    return out


def wiki_pages(conn, sconn) -> list[dict]:
    """所有者维基里进「动态」栏的条目（mediawiki.on_site 关着时一条都没有），`category` 是算池子的那几个分类。"""
    import inhouse_api
    import inhouse_html
    return [{"id": item_id("mediawiki.page", e["id"]), "type": "Article", "platform": "mediawiki.page",
             "url": inhouse_html.wiki_path(e["title"]), "name": e["display_title"], "summary": e["excerpt"],
             "published": e["created_at"] or e["edited_at"], "category": e["categories"]}
            for e in inhouse_api.mw_pages(conn, {"feed": ["1"]})["items"]]


WECHAT_ID = re.compile(r"^[A-Za-z0-9_=-]+~\d+~\d+~[0-9a-f]{32}$")


def wechat_to_id(url: str) -> str | None:
    """原文地址里的 __biz、mid、idx、sn 四个参数连成跳转页用的号（跟前端 backend.ts 的 wechatToId 一样）；认不出来是 None。"""
    from urllib.parse import parse_qs, urlparse
    u = urlparse(url)
    if u.hostname != "mp.weixin.qq.com":
        return None
    q = parse_qs(u.query)
    wid = "~".join((q.get(k) or [""])[0] for k in ("__biz", "mid", "idx", "sn"))
    return wid if WECHAT_ID.match(wid) else None


def wechat_articles(conn, sconn) -> list[dict]:
    """公众号文章里这个站点勾选了的，点了经跳转页去腾讯那边看。日期是所有者填的发布日，没填用最后修改时间。"""
    out = []
    for a in _api().wechat_articles(conn, sconn)["items"]:
        wid = wechat_to_id(a["url"])
        if not wid:
            continue
        out.append({"id": item_id("wechat.article", a["id"]), "type": "Article", "platform": "wechat.article",
                    "url": to_link("wechat", "article", wid), "name": a["title"], "summary": a["digest"],
                    "published": a["published_on"] or a["created_at"]})
    return out


# ---- 影像 ----

FLICKR_IMG = re.compile(r"^https://live\.staticflickr\.com/\d+/\d+_[0-9a-f]+(?:_[a-z0-9]+)?\.(?:jpg|png|gif)$")
# 卡片上的图用这一档（Flickr 的 z，长边 640），跟前端原来一样。
CARD_SIZE = "z"


def _photos(conn, src: str) -> list[dict]:
    api = _api()
    since = api._flickr_since(conn, src)
    rows = conn.execute(f"SELECT {api.FLICKR_COLS} FROM {src}_photos WHERE last_seen_at >= %s", (since,)).fetchall()
    out = []
    for r in rows:
        p = api._flickr_item(r, since, src)
        taken = p["date_taken"] or ""
        # Piwigo 给的是 UTC 时刻，按访客时区显示；Flickr 的是相机钟点、不带时区，只取日期。
        published = (taken if taken.endswith("Z") else taken[:10]) or p["uploaded_at"]
        size = (p["sizes"] or {}).get(CARD_SIZE) or {}
        url = size.get("url") or ""
        item = {"id": item_id(f"{src}.photo", p["id"]), "type": "Video" if p["media"] == "video" else "Image",
                "platform": f"{src}.photo", "url": f"/photo/{p['id']}", "name": p["title"], "published": published,
                "category": p["media"]}
        if url.startswith("piwigo:") or FLICKR_IMG.match(url):
            item["image"] = _image(f"/image/{p['id']}/{CARD_SIZE}", size.get("width"), size.get("height"), (640, 427))
        out.append(item)
    return out


def piwigo_photos(conn, sconn) -> list[dict]:
    """所有者 Piwigo 里公开的照片和视频，点进本站的照片页。`category` 是 photo / video。"""
    return _photos(conn, "piwigo")


IG_TITLE_MAX = 60


def instagram_posts(conn, sconn) -> list[dict]:
    """所有者的 Instagram 帖子，大陆访客看不到（所有者定的）。`category` 是 single / carousel / video；
    标题是说明文字的第一行（太长截断），没有说明就没有标题。"""
    api = _api()
    rows = conn.execute(f"SELECT {api.IG_COLS} FROM instagram_media WHERE last_seen_at >= %s AND id IN (SELECT id FROM instagram_files)",
                        (api._ig_since(conn),)).fetchall()
    out = []
    for p in api._ig_items(conn, rows):
        kind = "carousel" if p["media"] == "carousel" else "video" if p["media"] == "video" else "single"
        item = {"id": item_id("instagram.post", p["shortcode"]), "type": "Video" if kind == "video" else "Image",
                "platform": "instagram.post", "url": to_link("instagram", "post", p["shortcode"]), "published": p["posted_at"],
                "category": kind, "region": NOT_CN}
        first = next((line.strip() for line in p["caption"].split("\n") if line.strip()), "")
        if first:
            item["name"] = first if len(first) <= IG_TITLE_MAX else first[:IG_TITLE_MAX] + "…"
        if p["cover"]["available"]:
            item["image"] = _image(f"/img/instagram/{p['cover']['id']}", p["cover"]["width"], p["cover"]["height"], (1080, 1080))
        out.append(item)
    return out


WIKIPEDIA_HOST = re.compile(r"^([a-z][a-z-]{1,15})\.wikipedia\.org$")


def commons_files(conn, sconn) -> list[dict]:
    """所有者在 Wikimedia Commons 上传、现在还有 Wikipedia 条目在用的文件，大陆访客看不到（所有者定的）。
    点了去用到它的那个 Wikipedia 条目（排第一的），标题是那个条目的标题。`category` 是 photo / video。"""
    api = _api()
    rows = conn.execute(
        "SELECT id, title, media, width, height, uploaded_at, usage, linked FROM commons_files WHERE last_seen_at >= %s AND thumb IS NOT NULL"
        " AND (jsonb_array_length(usage) > 0 OR jsonb_array_length(linked) > 0)", (api._cm_since(conn),)).fetchall()
    out = []
    for r in rows:
        page = next(((m.group(1), p["title"]) for p in api._cm_pages(r) if (m := WIKIPEDIA_HOST.match(p["wiki"])) and p["title"]), None)
        if not page:
            continue
        kind = "video" if r["media"] == "video" else "photo"
        out.append({"id": item_id("commons.file", r["id"]), "type": "Video" if kind == "video" else "Image",
                    "platform": "commons.file", "url": to_link("wikipedia", *page), "name": page[1].replace("_", " "),
                    "published": iso(r["uploaded_at"]), "category": kind, "region": NOT_CN,
                    "image": _image(f"/img/commons/{r['id']}", r["width"], r["height"], (640, 427))})
    return out


BILI_FILE = re.compile(r"^https://i[0-9]\.hdslb\.com/bfs/archive/([0-9a-f]{40}\.(?:jpe?g|png|gif|webp))$", re.I)
BILI_WIDTHS = (320, 480, 640, 960, 1280)
YT_ID = re.compile(r"^[0-9A-Za-z_-]{11}$")


def _bili_image(cover: str) -> dict | None:
    """B站封面按 16:10 裁的几档（经本站 /img/bilibili/{宽}/{文件}），url 是这几档的 Link，width、height 是卡片用的那一档（640）。"""
    m = BILI_FILE.match(cover or "")
    if not m:
        return None
    return {"type": "Image", "width": 640, "height": 400,
            "url": [{"type": "Link", "href": f"/img/bilibili/{w}/{m.group(1)}", "width": w, "height": w * 10 // 16} for w in BILI_WIDTHS]}


def _yt_image(v: dict) -> dict | None:
    """YouTube 缩略图：有 maxres 就用它（1280×720），没有就用一定有的 mq（320×180），经本站 /img/youtube/{视频号}/{档}。"""
    if not YT_ID.match(v["id"]):
        return None
    size, w, h = ("maxres", 1280, 720) if "/maxresdefault." in (v["thumbnail"] or "") else ("mq", 320, 180)
    return {"type": "Image", "url": f"/img/youtube/{v['id']}/{size}", "width": w, "height": h}


def video_works(conn, sconn) -> list[dict]:
    """视频作品（videos.on_site 关着时一条都没有）：B站和 YouTube 上同一个素材各一份时是一条（所有者在后台配的对），`variant` 是两份，
    渲染时按访客在哪挑（地理位置中立：大陆看 B站，别处看 YouTube）。只在 YouTube 上的大陆访客看不到。"""
    api = _api()
    if not api.videos_on():
        return []
    out = []
    for w in api._works(conn, sconn):
        b, y = w["bilibili"], w["youtube"]
        variants = []
        if b:
            variants.append({"platform": "bilibili", "id": b["bvid"], "url": f"/video/{b['bvid']}", "name": b["title"],
                             "published": b["published_at"], "image": _bili_image(b["cover"]), "preferRegion": ["CN"]})
        if y:
            variants.append({"platform": "youtube", "id": y["id"], "url": f"/video/{y['id']}", "name": y["title"],
                             "published": y["published_at"], "image": _yt_image(y), "preferRegion": ["*"]})
        first = variants[0]
        item = {"id": item_id("video.work", first["id"]), "type": "Video", "platform": "video.work", "url": first["url"],
                "name": first["name"], "published": first["published"], "variant": variants}
        if not b:
            item["region"] = NOT_CN
        out.append(item)
    return out


ZHIMG = re.compile(r"^https://pic[0-9a-z]*\.zhimg\.com/(?:\d+/)?(v2-[0-9a-f]{32})(?:_[0-9a-z]+)?\.(?:jpe?g|png|webp|gif)(?:[?#].*)?$", re.I)


def zhihu_videos(conn, sconn) -> list[dict]:
    """所有者的知乎视频（videos.on_site 关着时一条都没有），点了经跳转页直接去知乎；封面经本站 /img/zhihu/{文件}_720w.webp。"""
    api = _api()
    if not api.videos_on():
        return []
    rows = conn.execute(
        "SELECT c.id, c.title, c.created_at, v.cover, v.width, v.height FROM zhihu_contents c JOIN zhihu_videos v ON v.id = c.id"
        " WHERE c.content_type = 'zvideo' AND c.last_seen_at >= %s", (api._gone_before(conn),)).fetchall()
    out = []
    for r in rows:
        token = r["id"].split(":", 1)[1]
        item = {"id": item_id("zhihu.zvideo", token), "type": "Video", "platform": "zhihu.zvideo",
                "url": to_link("zhihu", "zvideo", token), "name": r["title"], "published": iso(r["created_at"])}
        m = ZHIMG.match(r["cover"] or "")
        if m:
            ok = (r["width"] or 0) > 0 and (r["height"] or 0) > 0
            item["image"] = _image(f"/img/zhihu/{m.group(1).lower()}_720w.webp", r["width"] if ok else 640, r["height"] if ok else 360, (640, 360))
        out.append(item)
    return out


# ---- 作品 ----

def douban_works(conn, sconn) -> list[dict]:
    """所有者豆瓣人物页上的图书作品，按人物页的顺序（出版时间新到旧）。`featured` 是这个站点指定的代表作品；
    `summary` 是豆瓣上的简介，`content` 是所有者在后台填的作品说明，`attachment` 里是他选的配图（带题注）和作品专站链接。"""
    api = _api()
    out = []
    for w in api.douban_works(conn, api.featured_ids(sconn), api.showcase(sconn))["items"]:
        item = {"id": item_id("douban.work", w["id"]), "type": ["Document", "schema:Book"], "platform": "douban.work",
                "url": to_link("douban", "book", w["id"]), "name": w["title"], "datePublished": w["year"],
                "summary": w["intro"], "featured": w["featured"]}
        if w["subtitle"]:
            item["alternativeHeadline"] = w["subtitle"]
        if w["cover"]:
            item["image"] = _image(f"/img/douban/{w['id']}/{w['cover']}", w["cover_width"], w["cover_height"], (540, 783))
        sc, attach = w["showcase"], []
        if sc["intro"]:
            item["content"] = sc["intro"]
            item["mediaType"] = "text/plain"
        if sc["photo"]:
            attach.append({**_image(f"/img/douban-photo/{sc['photo']['id']}", sc["photo"]["width"], sc["photo"]["height"], (800, 600)),
                           "name": sc["photo"]["caption"]})
        if sc["link"]:
            attach.append({"type": "Link", "href": f"/to/work/{w['id']}", "rel": ["alternate"]})
        if attach:
            item["attachment"] = attach
        out.append(item)
    return out


# ---- 兴趣 ----

def github_rows(conn) -> list[dict]:
    """所有者组织（config.json 的 github.org）现在还在的公开仓库，最近推送过的在前。"""
    since = int(store.kv_get(conn, "github:last_full_list_at", "0"))
    return conn.execute(
        "SELECT id, name, description, language, homepage, topics, stars, fork, archived, size, created_at, pushed_at, commits FROM github_repos"
        " WHERE last_seen_at >= %s ORDER BY pushed_at DESC, name", (since,)).fetchall()


def github_repos(conn, sconn) -> list[dict]:
    """GitHub 仓库（ForgeFed 的 Repository）。`updated` 是任何分支最近一次推送；`recent` 是所有分支里最新的三笔提交
    （ForgeFed 的 Commit：`summary` 是提交说明的第一行，`committed` 是提交时刻，`branch` 是所在分支）；热度是星数。"""
    org = str(cfg("github", "org") or "")
    owner = {"type": "Organization", "name": org, "url": f"https://github.com/{org}", "platform": "github"}
    out = []
    for r in github_rows(conn):
        item = {
            "id": item_id("github.repo", r["id"]),
            "type": "Repository",
            "platform": "github.repo",
            "name": r["name"],
            "url": to_link("github", "repo", r["name"]),
            "published": iso(r["created_at"]),
            "updated": iso(r["pushed_at"]),
            "attributedTo": owner,
            "heat": r["stars"],
            "recent": [{"type": "Commit", "hash": c["sha"], "summary": c["message"], "committed": iso(c["date"]),
                        "branch": c.get("branch", "")} for c in r["commits"] or []],
        }
        if r["description"]:
            item["summary"] = r["description"]
        out.append(item)
    return out


# 平台号 → (取条目的函数, 跟站点无关、可以在进程里留一会儿)
SOURCES = {
    "weibo.quote": (weibo_quotes, True),
    "zhihu.excerpt": (zhihu_excerpts, False),
    "zhihu.answer": (zhihu_answers, True),
    "douban.review": (douban_reviews, True),
    "wordpress.post": (wordpress_posts, False),
    "mediawiki.page": (wiki_pages, True),
    "wechat.article": (wechat_articles, False),
    "piwigo.photo": (piwigo_photos, True),
    "instagram.post": (instagram_posts, True),
    "commons.file": (commons_files, True),
    "video.work": (video_works, False),
    "zhihu.zvideo": (zhihu_videos, True),
    "douban.work": (douban_works, False),
    "github.repo": (github_repos, True),
}


def load(conn, sconn, platform: str) -> list[dict]:
    fn, shared = SOURCES[platform]
    if not shared or CACHE_SECONDS <= 0:
        return fn(conn, sconn)
    with _lock:
        hit = _cache.get(platform)
        if hit and time.monotonic() - hit[0] >= CACHE_SECONDS and platform not in _refreshing:
            _refreshing.add(platform)
            threading.Thread(target=_refresh, args=(platform,), daemon=True).start()
    if hit:
        return hit[1]
    items = fn(conn, sconn)
    with _lock:
        _cache[platform] = (time.monotonic(), items)
    return items


def _refresh(platform: str) -> None:
    """在后台换新一个平台的条目（只用于跟站点无关的平台，用不到站点库）。换不成就接着用旧的，下一次过期再试。"""
    try:
        with store.connect() as conn:
            items = SOURCES[platform][0](conn, None)
        with _lock:
            _cache[platform] = (time.monotonic(), items)
    except Exception as e:
        log(f"items: 换新 {platform} 的条目出错 {e!r}，接着用旧的")
    finally:
        with _lock:
            _refreshing.discard(platform)
