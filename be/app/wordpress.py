"""WordPress：所有者自己的 WordPress（多站点，在内网里，由运维管理）里各站点已发布的文章和页面。

所有者在自己的 WordPress（config.json 的 wordpress.host）上写和改，那个地址前面有门禁、公众进不去；这里在内网读它的 REST 接口（inhouse.py），不登录，
所以拿到的只有已发布的——草稿、待审、私密的接口本来就不给，哪篇上站由所有者在 WordPress 里发不发布决定。
每个站点（config.json 的 wordpress.sites，写站点的路径，主站是空串）每轮：
- 站点信息（名字、副标题）。站点标了已删除、已归档时 WordPress 回 410，那就跳过它，它的内容下一步按没了算；
- 文章、页面先只列号和修改时间，跟库里的不一样（或者到了每天一次的全量重取）才取正文：正文是 WordPress 渲染好的 HTML，
  表格短代码这些都处理过了。表格本身改了文章的修改时间不会动，所以要有全量重取；
- 分类、标签、媒体库整份列一遍，都很小。媒体只记地址和尺寸，图不下载。
有一个站点没取全，这一轮就不算取过全量：没拿到的不能当成已经撤了。没了的靠 last_seen_at 判断，不删行。
"""

import json
from datetime import datetime, timezone
from urllib.parse import urlparse

import inhouse
from common import cfg, log, now
from store import kv_get, kv_set, set_status

JOB = "wordpress"
PER_PAGE = 100
# 翻页的保险：翻到这么多页还没完，就是接口报的总页数不对劲了。
MAX_PAGES = 200
# 取不到时隔多久再试。
RETRY = 600
KINDS = {"post": "posts", "page": "pages"}
KIND_LABEL = {"post": "文章", "page": "页面"}
TAXONOMIES = {"category": "categories", "post_tag": "tags"}
SITE_FIELDS = "name,description,url,home,gmt_offset,timezone_string"
POST_FIELDS = "id,date_gmt,modified_gmt,slug,type,link,title,content,excerpt,featured_media,sticky,format,categories,tags"
TERM_FIELDS = "id,name,slug,parent,count,taxonomy"
MEDIA_FIELDS = "id,date_gmt,modified_gmt,slug,title,alt_text,mime_type,media_details,source_url,post"
UPLOADS = "/wp-content/uploads/"


class SiteGone(Exception):
    """站点不可用：标了已删除、已归档或垃圾站点，WordPress 对不登录的请求回 410。"""


def every() -> int:
    return cfg(JOB, "every_seconds")


def _path(site: str, route: str) -> str:
    return (f"/{site}" if site else "") + "/wp-json" + route


def _all(site: str, route: str, **params) -> list[dict]:
    """把一个分页的列表接口翻完。总页数在响应头 X-WP-TotalPages 里。"""
    out, page, pages = [], 1, 1
    while page <= pages:
        data, headers = inhouse.get_json(JOB, _path(site, route), {**params, "per_page": PER_PAGE, "page": page})
        try:
            pages = int(headers.get("x-wp-totalpages", "1"))
        except ValueError:
            raise inhouse.FetchError(f"{route} 的总页数认不出来：{headers.get('x-wp-totalpages')!r}")
        if not isinstance(data, list):
            raise inhouse.FetchError(f"{route} 的响应不是列表")
        out += data
        page += 1
        if page > MAX_PAGES:
            raise inhouse.FetchError(f"{route} 翻了 {MAX_PAGES} 页还没完，总页数 {pages} 不对劲")
    return out


def _ts(s: str) -> int:
    """WordPress 给的 GMT 时间是不带时区的 YYYY-MM-DDTHH:MM:SS。"""
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())


def _upload_path(url: str) -> str:
    """上传文件在程序里的地址：从 /wp-content/uploads/ 起。多站点的地址前面带站点路径（/asahi/wp-content/…），那一段去掉。"""
    path = urlparse(url).path
    at = path.find(UPLOADS)
    return path[at:] if at >= 0 else ""


def fetch_site(site: str) -> dict:
    try:
        d, _ = inhouse.get_json(JOB, _path(site, "/"), {"_fields": SITE_FIELDS})
    except inhouse.FetchError as e:
        if e.status == 410:
            raise SiteGone(site)
        raise
    if not isinstance(d, dict) or not isinstance(d.get("name"), str):
        raise inhouse.FetchError(f"站点 /{site} 的信息认不出来")
    return {"site": site, "name": d["name"], "description": d.get("description") or "", "url": d.get("home") or d.get("url") or "", "raw": d}


def list_modified(site: str, kind: str) -> dict[int, str]:
    """一个站点已发布的文章（或页面）：号 → 修改时间。"""
    try:
        return {int(p["id"]): p["modified_gmt"] for p in _all(site, f"/wp/v2/{KINDS[kind]}", _fields="id,modified_gmt")}
    except (KeyError, TypeError, ValueError) as e:
        raise inhouse.FetchError(f"站点 /{site} 的{KIND_LABEL[kind]}列表认不出来：{e!r}")


def _post(site: str, kind: str, p: dict) -> dict:
    return {
        "site": site,
        "id": int(p["id"]),
        "kind": kind,
        "slug": p.get("slug") or "",
        "link": p.get("link") or "",
        "title": p["title"]["rendered"],
        "excerpt": (p.get("excerpt") or {}).get("rendered") or "",
        "content": p["content"]["rendered"],
        "published_at": _ts(p["date_gmt"]),
        "modified_at": _ts(p["modified_gmt"]),
        "modified": p["modified_gmt"],
        "categories": [int(x) for x in p.get("categories") or []],
        "tags": [int(x) for x in p.get("tags") or []],
        "featured_media": int(p.get("featured_media") or 0),
        "sticky": bool(p.get("sticky")),
        "format": p.get("format") or "standard",
        "raw": {k: v for k, v in p.items() if k != "content"},
    }


def fetch_posts(site: str, kind: str, ids: list[int]) -> list[dict]:
    """按号取文章（或页面）的全部字段，一次最多 PER_PAGE 篇。列完之后又撤回的这里就没有，少几篇是正常的。"""
    out = []
    for i in range(0, len(ids), PER_PAGE):
        chunk = ids[i:i + PER_PAGE]
        try:
            out += [_post(site, kind, p) for p in _all(site, f"/wp/v2/{KINDS[kind]}", include=",".join(map(str, chunk)), _fields=POST_FIELDS)]
        except (KeyError, TypeError, ValueError) as e:
            raise inhouse.FetchError(f"站点 /{site} 的{KIND_LABEL[kind]}认不出来：{e!r}")
    return out


def fetch_terms(site: str) -> list[dict]:
    out = []
    for taxonomy, route in TAXONOMIES.items():
        try:
            out += [{"site": site, "taxonomy": taxonomy, "id": int(t["id"]), "name": t["name"], "slug": t.get("slug") or "",
                     "parent": int(t.get("parent") or 0), "count": int(t.get("count") or 0), "raw": t}
                    for t in _all(site, f"/wp/v2/{route}", _fields=TERM_FIELDS)]
        except (KeyError, TypeError, ValueError) as e:
            raise inhouse.FetchError(f"站点 /{site} 的 {route} 认不出来：{e!r}")
    return out


def _media(site: str, m: dict) -> dict | None:
    path = _upload_path(m.get("source_url") or "")
    if not path:
        return None
    details = m.get("media_details") if isinstance(m.get("media_details"), dict) else {}
    sizes = {}
    for name, s in (details.get("sizes") or {}).items():
        sp = _upload_path(s.get("source_url") or "")
        # full 就是原文件，不重复记。
        if sp and name != "full":
            sizes[name] = {"path": sp, "width": int(s.get("width") or 0), "height": int(s.get("height") or 0)}
    return {"site": site, "id": int(m["id"]), "post": int(m.get("post") or 0), "mime": m.get("mime_type") or "", "path": path,
            "width": int(details.get("width") or 0), "height": int(details.get("height") or 0), "alt": m.get("alt_text") or "",
            "title": (m.get("title") or {}).get("rendered") or "", "sizes": sizes, "raw": m}


def fetch_media(site: str) -> list[dict]:
    try:
        return [x for x in (_media(site, m) for m in _all(site, "/wp/v2/media", _fields=MEDIA_FIELDS)) if x]
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise inhouse.FetchError(f"站点 /{site} 的媒体库认不出来：{e!r}")


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False)


def save(conn, info: dict, posts: list[dict], unchanged: list[int], terms: list[dict], media: list[dict], seen_at: int) -> None:
    """一个站点这一轮取到的全部存下去，最后一起提交。unchanged 是没变、没重取的文章号，只把 last_seen_at 往前推。"""
    site = info["site"]
    conn.execute(
        "INSERT INTO wordpress_sites (site, name, description, url, raw, first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (site) DO UPDATE SET name = excluded.name, description = excluded.description, url = excluded.url,"
        " raw = excluded.raw, last_seen_at = excluded.last_seen_at",
        (site, info["name"], info["description"], info["url"], _j(info["raw"]), seen_at, seen_at))
    for p in posts:
        conn.execute(
            """INSERT INTO wordpress_posts (site, id, kind, slug, link, title, excerpt, content, published_at, modified_at, modified,
                                            categories, tags, featured_media, sticky, format, raw, first_seen_at, last_seen_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (site, id) DO UPDATE SET
                 kind = excluded.kind, slug = excluded.slug, link = excluded.link, title = excluded.title, excerpt = excluded.excerpt,
                 content = excluded.content, published_at = excluded.published_at, modified_at = excluded.modified_at,
                 modified = excluded.modified, categories = excluded.categories, tags = excluded.tags,
                 featured_media = excluded.featured_media, sticky = excluded.sticky, format = excluded.format, raw = excluded.raw,
                 last_seen_at = excluded.last_seen_at""",
            (site, p["id"], p["kind"], p["slug"], p["link"], p["title"], p["excerpt"], p["content"], p["published_at"], p["modified_at"],
             p["modified"], _j(p["categories"]), _j(p["tags"]), p["featured_media"], p["sticky"], p["format"], _j(p["raw"]), seen_at, seen_at))
    conn.execute("UPDATE wordpress_posts SET last_seen_at = %s WHERE site = %s AND id = ANY(%s)", (seen_at, site, unchanged))
    for t in terms:
        conn.execute(
            "INSERT INTO wordpress_terms (site, taxonomy, id, name, slug, parent, count, raw, first_seen_at, last_seen_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (site, taxonomy, id) DO UPDATE SET name = excluded.name, slug = excluded.slug, parent = excluded.parent,"
            " count = excluded.count, raw = excluded.raw, last_seen_at = excluded.last_seen_at",
            (site, t["taxonomy"], t["id"], t["name"], t["slug"], t["parent"], t["count"], _j(t["raw"]), seen_at, seen_at))
    for m in media:
        conn.execute(
            "INSERT INTO wordpress_media (site, id, post, mime, path, width, height, alt, title, sizes, raw, first_seen_at, last_seen_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (site, id) DO UPDATE SET post = excluded.post, mime = excluded.mime, path = excluded.path, width = excluded.width,"
            " height = excluded.height, alt = excluded.alt, title = excluded.title, sizes = excluded.sizes, raw = excluded.raw,"
            " last_seen_at = excluded.last_seen_at",
            (site, m["id"], m["post"], m["mime"], m["path"], m["width"], m["height"], m["alt"], m["title"], _j(m["sizes"]), _j(m["raw"]),
             seen_at, seen_at))
    conn.commit()


def sync_site(conn, site: str, refresh: bool, seen_at: int) -> int:
    """取一个站点、存下去，返回这一轮取了几篇正文。站点不可用抛 SiteGone，取不全抛 FetchError（什么都不存）。"""
    info = fetch_site(site)
    known = {r["id"]: r["modified"] for r in conn.execute("SELECT id, modified FROM wordpress_posts WHERE site = %s", (site,)).fetchall()}
    posts, unchanged = [], []
    for kind in KINDS:
        listed = list_modified(site, kind)
        changed = {i for i, m in listed.items() if refresh or known.get(i) != m}
        posts += fetch_posts(site, kind, sorted(changed))
        unchanged += [i for i in listed if i not in changed]
    # 列出来了、要重取却没取到的（列完之后刚撤回）不动它，下一轮它就不在列表里了。
    save(conn, info, posts, unchanged, fetch_terms(site), fetch_media(site), seen_at)
    return len(posts)


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"wordpress: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    """跑一轮。按常规间隔再跑就返回 None；要另定重试时间就返回多少秒后再跑。"""
    if not inhouse.configured(JOB):
        _report(conn, "ok", "还没接上：config.json 的 wordpress.base 空着，填上 ogn-wp 的内网地址才开始取")
        return None
    started = now()
    refresh = started - int(kv_get(conn, "wordpress:last_refresh_at", "0")) >= cfg(JOB, "refresh_seconds")
    fetched, gone = 0, []
    for site in cfg(JOB, "sites"):
        try:
            fetched += sync_site(conn, site, refresh, started)
        except SiteGone:
            gone.append(f"/{site}")
        except inhouse.FetchError as e:
            conn.rollback()
            _report(conn, "error", f"站点 /{site} 没取全：{e}")
            return RETRY
    kv_set(conn, "wordpress:last_full_list_at", started)
    if refresh:
        kv_set(conn, "wordpress:last_refresh_at", started)
    c = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE kind = 'post') AS posts, COUNT(*) FILTER (WHERE kind = 'page') AS pages,"
        " COUNT(DISTINCT site) AS sites FROM wordpress_posts WHERE last_seen_at >= %s", (started,)).fetchone()
    media = conn.execute("SELECT COUNT(*) AS n FROM wordpress_media WHERE last_seen_at >= %s", (started,)).fetchone()["n"]
    note = f"；{'、'.join(gone)} 不可用（标了已删除或归档），跳过" if gone else ""
    _report(conn, "ok", f"文章 {c['posts']} 篇、页面 {c['pages']} 个、媒体 {media} 个；本轮取正文 {fetched} 篇{'（全量重取）' if refresh else ''}{note}",
            posts=c["posts"], pages=c["pages"], media=media)
    return None
