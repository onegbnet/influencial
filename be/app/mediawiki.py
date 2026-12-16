"""MediaWiki：所有者自己的维基（内网里的，由运维管理）里的页面和上传的文件。

所有者在自己的维基（config.json 的 mediawiki.host）上写和改，那个地址前面有门禁、公众进不去；这里在内网读它的 api.php（inhouse.py），不登录。每轮：
- 站点信息（站名、首页、各名字空间的名字），存在 kv 的 mediawiki:siteinfo 里；
- 把要的名字空间（config.json 的 mediawiki.namespaces：0 正文、6 文件、14 分类）里的页面列一遍，带 touched 和最后一版的时间；
  touched 跟库里的不一样（或者到了每天一次的全量重取、还没记过创建时间）才逐页解析：`action=parse` 给解析好的正文、所属分类、站内链接、
  用到的文件、章节和源码，另问一次第一版的时间当页面的创建时间。
  touched 在页面自己改了、它用到的页面变了（比如链到的页面建出来了）时都会动；皮肤、扩展、设置变了它不动，所以要有全量重取；
- 上传的文件整份列一遍：地址、尺寸、类型。图不下载。
列表没取全，这一轮就不算取过全量。有页面没解析成，留着上一次的内容，这一轮记 error、过一会儿再试。删了的靠 last_seen_at 判断，不删行。
"""

import json
from datetime import datetime
from urllib.parse import urlparse

import inhouse
from common import cfg, log, now
from store import kv_get, kv_set, set_status

JOB = "mediawiki"
# 翻页的保险：一个列表续了这么多次还没完，就是接口不对劲了。
MAX_REQUESTS = 200
# 取不到时隔多久再试。
RETRY = 600
PARSE_PROPS = "text|displaytitle|categories|links|images|sections|revid|wikitext"


def every() -> int:
    return cfg(JOB, "every_seconds")


def _api(**params) -> dict:
    d, _ = inhouse.get_json(JOB, str(cfg(JOB, "api")), {"format": "json", "formatversion": 2, **params})
    if not isinstance(d, dict):
        raise inhouse.FetchError(f"{params.get('action')} 的响应不是对象")
    if "error" in d:
        e = d["error"] if isinstance(d["error"], dict) else {}
        raise inhouse.FetchError(f"接口报错 {e.get('code')}：{e.get('info')}")
    return d


def _query_pages(**params) -> dict[int, dict]:
    """一个按页面给结果的 query，照 continue 续到完，同一个页面分几批给的合在一起。"""
    pages, cont = {}, {}
    for _ in range(MAX_REQUESTS):
        d = _api(action="query", **params, **cont)
        try:
            for p in (d.get("query") or {}).get("pages") or []:
                pages.setdefault(int(p["pageid"]), {}).update(p)
        except (KeyError, TypeError, ValueError) as e:
            raise inhouse.FetchError(f"页面列表认不出来：{e!r}")
        cont = d.get("continue")
        if not cont:
            return pages
    raise inhouse.FetchError(f"页面列表续了 {MAX_REQUESTS} 次还没完")


def _ts(s: str) -> int:
    """维基给的是 UTC 的 YYYY-MM-DDTHH:MM:SSZ。"""
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())


def fetch_siteinfo() -> dict:
    d = _api(action="query", meta="siteinfo", siprop="general|namespaces")
    try:
        g = d["query"]["general"]
        return {"sitename": g["sitename"], "mainpage": g.get("mainpage") or "", "articlepath": g.get("articlepath") or "",
                "lang": g.get("lang") or "", "generator": g.get("generator") or "",
                "namespaces": {str(n["id"]): n.get("name") or "" for n in d["query"]["namespaces"].values()}}
    except (KeyError, TypeError, AttributeError) as e:
        raise inhouse.FetchError(f"站点信息认不出来：{e!r}")


def list_pages(ns: int) -> dict[int, dict]:
    """一个名字空间里的全部页面：页面号 → 列表给的条目（title、touched、lastrevid、length、是不是重定向、最后一版的时间）。"""
    pages = _query_pages(generator="allpages", gapnamespace=ns, gaplimit="max", prop="info|revisions", rvprop="ids|timestamp")
    for p in pages.values():
        try:
            p["touched"], p["title"]
            _ts(p["revisions"][0]["timestamp"])
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise inhouse.FetchError(f"页面 {p.get('pageid')} 的列表条目认不出来：{e!r}")
    return pages


def fetch_files() -> list[dict]:
    """上传到这个维基的全部文件。文件页上没有文件的（只有说明、文件已经删了）跳过；维基开着「从维基共享资源取同名文件」，
    本地没有文件的文件页会对上共享资源里不相干的同名图（imagerepository 不是 local），那种也跳过。"""
    out = []
    for p in _query_pages(generator="allpages", gapnamespace=6, gaplimit="max", prop="imageinfo", iiprop="url|size|mime|timestamp|sha1").values():
        try:
            info = (p.get("imageinfo") or [None])[0]
            if not info or not info.get("url") or p.get("imagerepository") != "local":
                continue
            out.append({
                # 文件名用下划线的写法，跟解析结果里 images 给的一样；标题里的是空格。
                "name": p["title"].split(":", 1)[1].replace(" ", "_"),
                "path": urlparse(info["url"]).path,
                "width": int(info.get("width") or 0), "height": int(info.get("height") or 0), "size": int(info.get("size") or 0),
                "mime": info.get("mime") or "", "sha1": info.get("sha1") or "", "uploaded_at": _ts(info["timestamp"]), "raw": p,
            })
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
            raise inhouse.FetchError(f"文件 {p.get('title')} 的信息认不出来：{e!r}")
    return out


def fetch_created(pageid: int) -> int:
    """页面的创建时间：第一版的时间。列表一次给很多页时只给得出最后一版，第一版要按页单独问。"""
    d = _api(action="query", prop="revisions", pageids=pageid, rvdir="newer", rvlimit=1, rvprop="timestamp")
    try:
        return _ts(d["query"]["pages"][0]["revisions"][0]["timestamp"])
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise inhouse.FetchError(f"页面 {pageid} 的第一版认不出来：{e!r}")


def parse_page(p: dict) -> dict:
    """解析一个页面，拼成要存的一行。p 是列表给的条目。"""
    d = _api(action="parse", pageid=p["pageid"], prop=PARSE_PROPS, disablelimitreport=1, disableeditsection=1, disabletoc=1)
    created_at = fetch_created(p["pageid"])
    redirect_to = None
    if p.get("redirect"):
        r = (_api(action="query", pageids=p["pageid"], redirects=1).get("query") or {}).get("redirects") or []
        redirect_to = r[0].get("to") if r else None
    try:
        x = d["parse"]
        return {
            "id": int(p["pageid"]), "ns": int(p["ns"]), "title": p["title"], "touched": p["touched"],
            "revid": int(p.get("lastrevid") or x.get("revid") or 0), "edited_at": _ts(p["revisions"][0]["timestamp"]), "created_at": created_at,
            "length": int(p.get("length") or 0), "redirect_to": redirect_to,
            "display_title": x.get("displaytitle") or p["title"], "html": x["text"], "wikitext": x.get("wikitext") or "",
            "categories": [c["category"] for c in x.get("categories") or [] if not c.get("hidden")],
            "links": [{"ns": int(l["ns"]), "title": l["title"], "exists": bool(l.get("exists"))} for l in x.get("links") or []],
            "images": list(x.get("images") or []), "sections": x.get("sections") or [], "raw": p,
        }
    except (KeyError, TypeError, ValueError) as e:
        raise inhouse.FetchError(f"页面 {p['pageid']} 的解析结果认不出来：{e!r}")


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False)


def save_page(conn, x: dict, seen_at: int) -> None:
    conn.execute(
        """INSERT INTO mediawiki_pages (id, ns, title, touched, revid, edited_at, created_at, length, redirect_to, display_title, html, wikitext,
                                        categories, links, images, sections, raw, first_seen_at, last_seen_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (id) DO UPDATE SET
             ns = excluded.ns, title = excluded.title, touched = excluded.touched, revid = excluded.revid, edited_at = excluded.edited_at,
             created_at = excluded.created_at,
             length = excluded.length, redirect_to = excluded.redirect_to, display_title = excluded.display_title, html = excluded.html,
             wikitext = excluded.wikitext, categories = excluded.categories, links = excluded.links, images = excluded.images,
             sections = excluded.sections, raw = excluded.raw, last_seen_at = excluded.last_seen_at""",
        (x["id"], x["ns"], x["title"], x["touched"], x["revid"], x["edited_at"], x["created_at"], x["length"], x["redirect_to"], x["display_title"], x["html"],
         x["wikitext"], _j(x["categories"]), _j(x["links"]), _j(x["images"]), _j(x["sections"]), _j(x["raw"]), seen_at, seen_at))
    conn.commit()


def save_files(conn, files: list[dict], seen_at: int) -> None:
    for f in files:
        conn.execute(
            "INSERT INTO mediawiki_files (name, path, width, height, size, mime, sha1, uploaded_at, raw, first_seen_at, last_seen_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (name) DO UPDATE SET path = excluded.path, width = excluded.width, height = excluded.height, size = excluded.size,"
            " mime = excluded.mime, sha1 = excluded.sha1, uploaded_at = excluded.uploaded_at, raw = excluded.raw, last_seen_at = excluded.last_seen_at",
            (f["name"], f["path"], f["width"], f["height"], f["size"], f["mime"], f["sha1"], f["uploaded_at"], _j(f["raw"]), seen_at, seen_at))
    conn.commit()


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"mediawiki: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    """跑一轮。按常规间隔再跑就返回 None；要另定重试时间就返回多少秒后再跑。"""
    if not inhouse.configured(JOB):
        _report(conn, "ok", "还没接上：config.json 的 mediawiki.base 空着，填上 mediawiki 的内网地址才开始取")
        return None
    started = now()
    refresh = started - int(kv_get(conn, "mediawiki:last_refresh_at", "0")) >= cfg(JOB, "refresh_seconds")
    try:
        info = fetch_siteinfo()
        listed: dict[int, dict] = {}
        for ns in cfg(JOB, "namespaces"):
            listed.update(list_pages(int(ns)))
        files = fetch_files()
    except inhouse.FetchError as e:
        _report(conn, "error", f"页面列表没取全：{e}")
        return RETRY
    if _j(info) != kv_get(conn, "mediawiki:siteinfo"):
        kv_set(conn, "mediawiki:siteinfo", _j(info))
    # 还没记过创建时间的（这一列是后加的）也要重取一次。
    known = {r["id"]: r["touched"] for r in conn.execute("SELECT id, touched FROM mediawiki_pages WHERE created_at IS NOT NULL").fetchall()}
    parsed, errors = set(), []
    for pid, p in listed.items():
        if not refresh and known.get(pid) == p["touched"]:
            continue
        try:
            save_page(conn, parse_page(p), started)
            parsed.add(pid)
        except inhouse.FetchError as e:
            errors.append(str(e))
    # 没重取的（没变的，和这一轮没解析成的）还在维基上，只把 last_seen_at 往前推；没解析成的留着上一次的 touched，下一轮再取。
    conn.execute("UPDATE mediawiki_pages SET last_seen_at = %s WHERE id = ANY(%s)", (started, [i for i in listed if i not in parsed]))
    save_files(conn, files, started)
    kv_set(conn, "mediawiki:last_full_list_at", started)
    if refresh and not errors:
        kv_set(conn, "mediawiki:last_refresh_at", started)
    c = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE ns = 0 AND redirect_to IS NULL) AS pages, COUNT(*) FILTER (WHERE ns = 14) AS categories"
        " FROM mediawiki_pages WHERE last_seen_at >= %s", (started,)).fetchone()
    counts = {"pages": c["pages"], "categories": c["categories"], "files": len(files)}
    message = f"页面 {c['pages']} 个、分类 {c['categories']} 个、文件 {len(files)} 个；本轮解析 {len(parsed)} 页{'（全量重取）' if refresh else ''}"
    if errors:
        _report(conn, "error", f"{message}；{len(errors)} 页没解析成，如 {errors[0]}", **counts)
        return RETRY
    _report(conn, "ok", message, **counts)
    return None
