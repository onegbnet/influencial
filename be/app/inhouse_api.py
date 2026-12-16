"""所有者自己的两个编辑后台（WordPress、MediaWiki）的读接口（接口进程用）：首页「动态」栏的两格、本站的文章页和条目页，
和正文里的图。数据是抓取任务（wordpress.py、mediawiki.py）存在数据源库里的；图不存，按地址到内网的 ogn-wp、ogn-mw 现取（inhouse.py），
只取表里有的。

- 只给还在的：WordPress 的文章撤回了、站点删了，维基的条目删了，last_seen_at 就早于最近一次取全列表的时间，按没了算。
- WordPress 的文章只给后台勾选了的（所有者定的：全部文章都列在后台，勾选的才在网站上显示）。勾选按站点存在令牌所属站点的库里
  （kv 的 wordpress:shown），正式站、预览站各勾各的。没勾的文章：列表里没有、单篇回 404、正文里链到它的去掉链接，
  只有它用到的图也不给。例外是 config.json 的 wordpress.all_shown_sites 里的站点（现在是建站手记，页脚链到它的文章列表）：
  已发布的文章全部显示，不用勾选，后台也不能勾。开关每次请求现读。
- 维基暂时整个不在网站上显示（所有者定的，内容照抓）：config.json 的 mediawiki.on_site 是 false 时，条目列表是空的、
  单个条目和图回 404，文章正文里链到维基的去掉链接。开关每次请求现读。
- 「动态」栏用的池子（feed=1）：WordPress 只要 config.json 里 wordpress.feed_sites 的站点（所有者定的）；
  维基按分类分池：mediawiki.feed_exclude_categories 里的分类（个人内容、跟作品栏重复的书、语义维基导入的杂项，连下级分类）里的条目整条不进；
  mediawiki.feed_ignore_categories 里的（维护用的跟踪分类，和所有者说暂时不放的分类）只是不算池子，条目还能凭别的分类进。
  一个分类都没剩下的条目（包括本来就没分类的，比如首页）不进池子。不进池子的照样有本站的页面（所有者定的）。
- 正文在给出去之前整理过（inhouse_html.py）：链接、图换成本站的地址，本站没有的去掉。
"""

import html
import json
import re
from datetime import datetime, timezone
from urllib.parse import quote, unquote

import inhouse
import inhouse_html
import store
from common import cfg

WP_KIND = "post"
MW_MAIN = 0
MW_CATEGORY = 14
SHOWN_KEY = "wordpress:shown"


class NotFound(Exception):
    pass


class BadShown(Exception):
    """后台存的勾选不对（给人看的原因）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def wiki_on() -> bool:
    return bool(cfg("mediawiki", "on_site"))


def _saved_shown(sconn) -> dict[str, list[int]]:
    """这个站点的后台勾选的文章：站点路径 → 文章号。还没存过就是一篇都没勾。"""
    saved = store.kv_get(sconn, SHOWN_KEY)
    return json.loads(saved) if saved else {}


def all_shown_sites() -> set[str]:
    """不用勾选、已发布的文章全部显示的站点。"""
    return set(cfg("wordpress", "all_shown_sites"))


class Shown:
    """网站上显示的文章：后台勾选了的，加上 all_shown_sites 里的站点的全部文章。只用来问某一篇（站点, 文章号）在不在里面，
    问的都是数据源库里现有的文章。"""

    def __init__(self, picked: set[tuple[str, int]], sites: set[str]):
        self.picked, self.sites = picked, sites

    def __contains__(self, key: tuple[str, int]) -> bool:
        return key[0] in self.sites or key in self.picked


def shown(sconn) -> Shown:
    return Shown({(site, int(i)) for site, ids in _saved_shown(sconn).items() for i in ids}, all_shown_sites())


def _since(conn, job: str) -> int:
    return int(store.kv_get(conn, f"{job}:last_full_list_at", "0"))


def _iso(ts: int | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _site_names(conn) -> dict[str, str]:
    since = _since(conn, "wordpress")
    return {r["site"]: r["name"] for r in conn.execute("SELECT site, name FROM wordpress_sites WHERE last_seen_at >= %s", (since,)).fetchall()}


def _term_names(conn, site: str | None = None) -> dict[tuple, str]:
    """(站点, 分类法, 号) → 名字。"""
    rows = conn.execute("SELECT site, taxonomy, id, name FROM wordpress_terms" + (" WHERE site = %s" if site is not None else ""),
                        (site,) if site is not None else ()).fetchall()
    return {(r["site"], r["taxonomy"], r["id"]): inhouse_html.text(r["name"]) for r in rows}


def _names(terms: dict, site: str, taxonomy: str, ids) -> list[str]:
    return [terms[(site, taxonomy, int(i))] for i in ids or [] if (site, taxonomy, int(i)) in terms]


def wp_sites(conn) -> dict:
    since = _since(conn, "wordpress")
    rows = conn.execute("SELECT site, name, description FROM wordpress_sites WHERE last_seen_at >= %s ORDER BY site", (since,)).fetchall()
    return {"items": [{"site": r["site"], "name": inhouse_html.text(r["name"]), "description": inhouse_html.text(r["description"])} for r in rows]}


def wp_posts(conn, sconn, q: dict) -> dict:
    """网站上显示的已发布文章（不含页面；勾选了的，加上全部显示的站点的），新到旧。site= 只要这几个站点（可以写几次），feed=1 只要进「动态」栏的站点。"""
    names = _site_names(conn)
    sites = set(names)
    if q.get("site"):
        sites &= {s for v in q["site"] for s in v.split(",")}
    if q.get("feed", [""])[-1] == "1":
        sites &= set(cfg("wordpress", "feed_sites"))
    rows = conn.execute(
        "SELECT site, id, title, content, published_at, modified_at, categories FROM wordpress_posts"
        " WHERE kind = %s AND site = ANY(%s) AND last_seen_at >= %s ORDER BY published_at DESC, site, id DESC",
        (WP_KIND, sorted(sites), _since(conn, "wordpress"))).fetchall()
    picked = shown(sconn)
    rows = [r for r in rows if (r["site"], r["id"]) in picked]
    terms = _term_names(conn)
    return {"items": [{
        "site": r["site"], "site_name": inhouse_html.text(names[r["site"]]), "id": r["id"], "title": inhouse_html.text(r["title"]),
        "excerpt": inhouse_html.excerpt(r["content"]), "published_at": _iso(r["published_at"]), "modified_at": _iso(r["modified_at"]),
        "categories": _names(terms, r["site"], "category", r["categories"]),
    } for r in rows]}


# 特色图片做页头背景用，取这一档（没有就用原图）：够清楚又不太大。
COVER_SIZE = "large"


def _cover_of(m: dict | None) -> dict | None:
    """媒体库里的一行 → {"path": 上传目录下的路径（解码后，前端经 /img/wp/ 取）, "width", "height"}；没有、不是图就是 None。"""
    if not m or m["mime"] not in IMAGE_TYPES or m["mime"] == "image/svg+xml":
        return None
    size = (m["sizes"] or {}).get(COVER_SIZE) or {}
    path, width, height = (size["path"], size["width"], size["height"]) if size.get("path") else (m["path"], m["width"], m["height"])
    if not path.startswith(inhouse_html.UPLOADS) or not width or not height:
        return None
    return {"path": unquote(path[len(inhouse_html.UPLOADS):]), "width": width, "height": height}


def _cover(conn, site: str, media_id: int) -> dict | None:
    """文章的特色图片；没设、媒体库里没有就是 None。"""
    if not media_id:
        return None
    return _cover_of(conn.execute("SELECT mime, path, width, height, sizes FROM wordpress_media WHERE site = %s AND id = %s AND last_seen_at >= %s",
                                  (site, media_id, _since(conn, "wordpress"))).fetchone())


def wp_post(conn, sconn, site: str, post_id: str) -> dict:
    """一篇文章，不在网站上显示的（后台没勾选、站点也不是全部显示）按没有算。"""
    if not post_id.isdigit() or len(post_id) > 18:
        raise NotFound()
    names = _site_names(conn)
    picked = shown(sconn)
    if site not in names or (site, int(post_id)) not in picked:
        raise NotFound()
    r = conn.execute(
        "SELECT site, id, title, content, published_at, modified_at, categories, tags, featured_media FROM wordpress_posts"
        " WHERE site = %s AND id = %s AND kind = %s AND last_seen_at >= %s",
        (site, int(post_id), WP_KIND, _since(conn, "wordpress"))).fetchone()
    if not r:
        raise NotFound()
    terms = _term_names(conn, site)
    return {
        "site": site, "site_name": inhouse_html.text(names[site]), "id": r["id"], "title": inhouse_html.text(r["title"]),
        "html": inhouse_html.clean(r["content"], lookup(conn, [r["content"]], picked)),
        "published_at": _iso(r["published_at"]), "modified_at": _iso(r["modified_at"]),
        "categories": _names(terms, site, "category", r["categories"]), "tags": _names(terms, site, "post_tag", r["tags"]),
        "cover": _cover(conn, site, r["featured_media"]),
    }


def admin_wp_posts(conn, sconn) -> dict:
    """后台「内容」的「动态」Tab：各站点（feed 是进不进首页「动态」栏，all_shown 是不是不用勾选、全部显示）和全部已发布的文章（新到旧），
    shown 是在不在这个站点的网站上显示（勾选了，或者站点全部显示）。"""
    since = _since(conn, "wordpress")
    sites = conn.execute("SELECT site, name FROM wordpress_sites WHERE last_seen_at >= %s ORDER BY site", (since,)).fetchall()
    rows = conn.execute(
        "SELECT site, id, title, content, published_at, categories FROM wordpress_posts"
        " WHERE kind = %s AND site = ANY(%s) AND last_seen_at >= %s ORDER BY published_at DESC, site, id DESC",
        (WP_KIND, [r["site"] for r in sites], since)).fetchall()
    picked = shown(sconn)
    terms = _term_names(conn)
    return {
        "sites": [{"site": r["site"], "name": inhouse_html.text(r["name"]), "feed": r["site"] in cfg("wordpress", "feed_sites"),
                   "all_shown": r["site"] in picked.sites} for r in sites],
        "items": [{"site": r["site"], "id": r["id"], "title": inhouse_html.text(r["title"]), "excerpt": inhouse_html.excerpt(r["content"]),
                   "published_at": _iso(r["published_at"]), "categories": _names(terms, r["site"], "category", r["categories"]),
                   "shown": (r["site"], r["id"]) in picked} for r in rows],
    }


def set_wp_shown(conn, sconn, body: dict) -> dict:
    """后台保存一个站点勾选的文章：body 是 {"site": 站点路径, "ids": [文章号, …]}，整个换掉这个站点的勾选，别的站点不动。
    只认这个站点现在已发布的文章，有不认识的就整个拒绝。"""
    site, ids = body.get("site"), body.get("ids")
    if not isinstance(site, str) or not isinstance(ids, list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in ids) or len(ids) > 5000:
        raise BadShown("bad_ids", "要是 {\"site\": 站点路径, \"ids\": [文章号, …]}")
    since = _since(conn, "wordpress")
    if site not in _site_names(conn):
        raise BadShown("unknown_site", f"没有这个站点：{site}")
    if site in all_shown_sites():
        raise BadShown("all_shown", f"站点 /{site} 的文章全部显示，不用勾选")
    live = {r["id"] for r in conn.execute("SELECT id FROM wordpress_posts WHERE site = %s AND kind = %s AND last_seen_at >= %s",
                                          (site, WP_KIND, since)).fetchall()}
    unknown = [x for x in ids if x not in live]
    if unknown:
        raise BadShown("unknown_post", f"站点 /{site} 没有这些已发布的文章：{', '.join(map(str, unknown[:5]))}")
    saved = _saved_shown(sconn)
    ids = sorted(set(ids), reverse=True)
    if ids:
        saved[site] = ids
    else:
        saved.pop(site, None)
    store.kv_set(sconn, SHOWN_KEY, json.dumps(saved, sort_keys=True))
    return {"site": site, "ids": ids}


def _cat(name: str) -> str:
    """分类名统一成空格的写法（解析结果里给的是下划线的）。"""
    return name.replace("_", " ").strip()


def _excluded_categories(conn) -> set[str]:
    """条目整条不进首页的分类，连它们的下级分类（分类页本身的所属分类就是它的上级）。"""
    out = {_cat(c) for c in cfg("mediawiki", "feed_exclude_categories")}
    parents = {}
    for r in conn.execute("SELECT title, categories FROM mediawiki_pages WHERE ns = %s AND last_seen_at >= %s",
                          (MW_CATEGORY, _since(conn, "mediawiki"))).fetchall():
        parents[_cat(r["title"].split(":", 1)[-1])] = {_cat(c) for c in r["categories"]}
    while True:
        more = {c for c, ps in parents.items() if c not in out and ps & out}
        if not more:
            return out
        out |= more


def mw_pages(conn, q: dict) -> dict:
    """维基的条目（正文名字空间、不是重定向的），按创建时间新到旧。feed=1 只要进「动态」栏的，categories 只剩算池子的那几个分类。"""
    if not wiki_on():
        return {"items": []}
    feed = q.get("feed", [""])[-1] == "1"
    rows = conn.execute(
        "SELECT id, title, display_title, html, created_at, edited_at, categories FROM mediawiki_pages"
        " WHERE ns = %s AND redirect_to IS NULL AND last_seen_at >= %s ORDER BY created_at DESC NULLS LAST, id DESC",
        (MW_MAIN, _since(conn, "mediawiki"))).fetchall()
    cats_of = {r["id"]: [_cat(c) for c in r["categories"]] for r in rows}
    if feed:
        excluded = _excluded_categories(conn)
        ignored = {_cat(c) for c in cfg("mediawiki", "feed_ignore_categories")}
        cats_of = {i: [c for c in cats if c not in ignored] for i, cats in cats_of.items() if not excluded & set(cats)}
    items = []
    for r in rows:
        # 池子里没有它（个人内容），或者它一个算池子的分类都不剩。
        cats = cats_of.get(r["id"])
        if cats is None or (feed and not cats):
            continue
        items.append({"id": r["id"], "title": r["title"], "display_title": inhouse_html.text(r["display_title"]) or r["title"],
                      "excerpt": inhouse_html.excerpt(r["html"]), "created_at": _iso(r["created_at"]), "edited_at": _iso(r["edited_at"]),
                      "categories": cats})
    return {"items": items}


def mw_page(conn, sconn, raw_title: str) -> dict:
    """一个条目。重定向页只给 redirect_to（目标的标题），由前端跳过去。"""
    if not wiki_on():
        raise NotFound()
    title = inhouse_html.wiki_norm(raw_title)
    r = conn.execute(
        "SELECT id, title, display_title, html, created_at, edited_at, categories, redirect_to FROM mediawiki_pages"
        " WHERE ns = %s AND title = %s AND last_seen_at >= %s",
        (MW_MAIN, title, _since(conn, "mediawiki"))).fetchone()
    if not r:
        raise NotFound()
    if r["redirect_to"]:
        return {"title": r["title"], "redirect_to": r["redirect_to"]}
    picked = shown(sconn)
    return {"id": r["id"], "title": r["title"], "display_title": inhouse_html.text(r["display_title"]) or r["title"],
            "html": inhouse_html.clean(r["html"], lookup(conn, [r["html"]], picked)),
            "created_at": _iso(r["created_at"]), "edited_at": _iso(r["edited_at"]), "categories": [_cat(c) for c in r["categories"]]}


def _flickr_ids(contents: list[str]) -> set[str]:
    """正文里可能是 Flickr 照片号的数字（只用来缩小查库的范围，是不是照片由库说了算）。"""
    return {m for c in contents for m in re.findall(r"(?<![0-9])([0-9]{6,20})(?![0-9])", c or "")}


def lookup(conn, contents: list[str], picked: Shown) -> inhouse_html.Lookup:
    """整理这几篇正文要查的：都很小（文章几百篇、条目和文件一千来个），整份取；Flickr 的照片几千张，只查正文里出现的号。
    picked 是网站上显示的文章（shown），只有它们算本站有；维基关着时本站一个条目、一个文件都没有。"""
    lk = inhouse_html.Lookup()
    wp_since, mw_since = _since(conn, "wordpress"), _since(conn, "mediawiki")
    lk.sites = set(_site_names(conn))
    for r in conn.execute("SELECT site, id FROM wordpress_posts WHERE kind = %s AND site = ANY(%s) AND last_seen_at >= %s",
                          (WP_KIND, sorted(lk.sites), wp_since)).fetchall():
        # 认地址用全部文章（看不出站点的旧地址，按号只在一个站点上有才算），给不给链接看勾没勾选。
        lk.post_sites.setdefault(r["id"], set()).add(r["site"])
        if (r["site"], r["id"]) in picked:
            lk.posts.add((r["site"], r["id"]))
    for r in conn.execute("SELECT path, sizes FROM wordpress_media WHERE site = ANY(%s) AND last_seen_at >= %s",
                          (sorted(lk.sites), wp_since)).fetchall():
        for p in [r["path"]] + [s.get("path") or "" for s in (r["sizes"] or {}).values()]:
            if p.startswith(inhouse_html.UPLOADS):
                lk.uploads.add(unquote(p[len(inhouse_html.UPLOADS):]))
    if wiki_on():
        for r in conn.execute("SELECT title FROM mediawiki_pages WHERE ns = %s AND last_seen_at >= %s", (MW_MAIN, mw_since)).fetchall():
            lk.wiki[inhouse_html.wiki_norm(r["title"])] = r["title"]
        for r in conn.execute("SELECT path FROM mediawiki_files WHERE last_seen_at >= %s", (mw_since,)).fetchall():
            if r["path"].startswith("/images/"):
                lk.wiki_files.add(unquote(r["path"][len("/images/"):]))
    info = json.loads(store.kv_get(conn, "mediawiki:siteinfo") or "{}")
    lk.namespaces |= {n.lower() for k, n in (info.get("namespaces") or {}).items() if k != "0" and n}
    ids = sorted(_flickr_ids(contents))
    if ids:
        since = int(store.kv_get(conn, "flickr:last_full_list_at", "0"))
        lk.flickr = {r["id"] for r in conn.execute("SELECT id FROM flickr_photos WHERE id = ANY(%s) AND last_seen_at >= %s",
                                                    (ids, since)).fetchall()}
    return lk


# 正文里引用上传文件的地方（图的 src、srcset，链到原图的 href）：/wp-content/uploads/ 后面到引号、空白为止。
UPLOAD_REF = re.compile(r"/wp-content/uploads/([^\"'<>\s]+)")


def _shown_uploads(conn, picked: Shown) -> set[str]:
    """网站上显示的文章正文里引用的上传文件（/wp-content/uploads/ 后面那一段，解码后的）。"""
    out = set()
    rows = conn.execute("SELECT site, id, content, featured_media FROM wordpress_posts WHERE kind = %s AND last_seen_at >= %s",
                        (WP_KIND, _since(conn, "wordpress"))).fetchall()
    media = {(m["site"], m["id"]): m for m in conn.execute(
        "SELECT site, id, mime, path, width, height, sizes FROM wordpress_media WHERE last_seen_at >= %s", (_since(conn, "wordpress"),)).fetchall()}
    for r in rows:
        if (r["site"], r["id"]) in picked:
            cover = _cover_of(media.get((r["site"], r["featured_media"])))
            if cover:
                out.add(cover["path"])
            for m in UPLOAD_REF.finditer(r["content"] or ""):
                out.add(unquote(re.split(r"[?#]", html.unescape(m.group(1)), maxsplit=1)[0]))
    return out


IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp", "image/svg+xml")


def _image(section: str, path: str) -> tuple[bytes, str]:
    try:
        data, headers = inhouse.get(section, path, accept="image/*")
    except inhouse.FetchError as e:
        if e.status == 404:
            raise NotFound()
        raise
    ctype = (headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype not in IMAGE_TYPES:
        raise NotFound()
    return data, ctype


def wp_upload(conn, sconn, rest: str) -> tuple[bytes, str]:
    """WordPress 上传的一个文件（原图或某一档缩略图）。rest 是 /wp-content/uploads/ 后面那一段（解码后的）。
    只给网站上显示的文章里用到的。"""
    picked = shown(sconn)
    if rest not in lookup(conn, [], picked).uploads or rest not in _shown_uploads(conn, picked):
        raise NotFound()
    return _image("wordpress", inhouse_html.UPLOADS + quote(rest))


def mw_image(conn, rest: str) -> tuple[bytes, str]:
    """维基的一个文件（原图或缩略图）。rest 是 /images/ 后面那一段（解码后的）。维基关着时一律没有。"""
    m = inhouse_html.MW_THUMB.match(rest)
    if (m.group(1) if m else rest) not in lookup(conn, [], set()).wiki_files:
        raise NotFound()
    return _image("mediawiki", "/images/" + quote(rest))
