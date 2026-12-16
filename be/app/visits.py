"""访问统计：记下首页的每一次打开，给后台的统计页按各种维度汇总（从本机 logflare 的统计模块搬来，口径照它）。

记录分两步（所有者定的「两种都要」）：
- 前端渲染页面时就记一条（create）：页面上的脚本被广告拦截挡掉也照样有；
- 页面上的脚本跑起来后，带着同一个编号回报屏幕宽度、触屏点数、是否自动化浏览器、标题和停留时长（enrich），
  补进同一条，不另记一条，所以脚本没被挡时也不会重复计数。

访客信息照 logflare 全存（所有者定的）：原始 IP、国家地区城市、经纬度、时区、运营商、语言、UA。
每个站点的库各有一张 visits 表（store.py）；每条还记下主机名，预览站每次发布另有一个地址，统计只看后台所在的那个（stats 的 self_host）。
会话是 IP + UA 的哈希（logflare 的算法），会话第一次出现记为首次访问。脚本认出的自动化浏览器（bot > 0）不进统计。

统计（stats）的参数和返回字段跟 logflare 的 /admin/api/analytics 一样，后台的统计页脚本是照它搬的：
时间范围 startTimestamp / endTimestamp（ISO，按整点对齐成闭区间），countMode pv 或 uv；
范围不到 24 小时按小时、否则按天出趋势，桶的键是 UTC 时间，由浏览器换成本地时间显示。
"""

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

from common import cfg, now

# ---- 浏览器、系统、设备（logflare 的 parseUA） ----

BROWSERS = [
    (r"OPR/(\d+)", "Opera"),
    (r"Edg/(\d+)", "Edge"),
    (r"SamsungBrowser/(\d+)", "Samsung"),
    (r"UCBrowser/(\d+)", "UC Browser"),
    (r"Firefox/(\d+)", "Firefox"),
    (r"Chrome/(\d+)", "Chrome"),
    (r"Version/(\d+).*Safari", "Safari"),
    (r"MSIE (\d+)", "IE"),
    (r"Trident.*rv:(\d+)", "IE"),
]
# 第三项不是 None 的，版本号固定用它（Linux、Chrome OS 不取版本）。
SYSTEMS = [
    (r"Windows NT (\d+\.\d+)", "Windows", None),
    (r"Mac OS X (\d+[._]\d+)", "macOS", None),
    (r"Android (\d+)", "Android", None),
    (r"iPhone OS (\d+[._]\d+)", "iOS", None),
    (r"iPad.*OS (\d+[._]\d+)", "iPadOS", None),
    (r"Linux", "Linux", ""),
    (r"CrOS", "Chrome OS", ""),
]


def parse_ua(ua: str) -> dict:
    out = {"browser": "", "browser_version": "", "os": "", "os_version": "", "device_type": "desktop", "device_model": ""}
    if not ua:
        return out
    for pat, name in BROWSERS:
        m = re.search(pat, ua)
        if m:
            out["browser"], out["browser_version"] = name, m.group(1) if m.groups() else ""
            break
    for pat, name, fixed in SYSTEMS:
        m = re.search(pat, ua)
        if m:
            out["os"] = name
            out["os_version"] = fixed if fixed is not None else (m.group(1) if m.groups() else "").replace("_", ".")
            break
    if "iPad" in ua or ("Android" in ua and "Mobile" not in ua):
        out["device_type"] = "tablet"
    elif re.search(r"Mobile|iPhone|Android", ua):
        out["device_type"] = "mobile"
    if "iPod" in ua:
        out["device_model"] = "iPod"
    elif "iPhone" in ua:
        out["device_model"] = "iPhone"
    elif "iPad" in ua:
        out["device_model"] = "iPad"
    else:
        m = re.search(r"Android[^;]*;\s*([^)]+)\)", ua)
        if m:
            out["device_model"] = re.sub(r"\s*Build/.*", "", m.group(1).strip())
    return out


def session_hash(ip: str, ua: str) -> str:
    """logflare 的 computeSession：对 `ip|ua` 做 JS 那种 32 位的 (h << 5) - h + c 哈希（按 UTF-16 码元），取绝对值的 36 进制。"""
    h = 0
    data = f"{ip}|{ua}".encode("utf-16-le")
    for i in range(0, len(data), 2):
        h = ((h << 5) - h + int.from_bytes(data[i:i + 2], "little")) & 0xFFFFFFFF
    if h >= 1 << 31:
        h -= 1 << 32
    n, digits = abs(h), "0123456789abcdefghijklmnopqrstuvwxyz"
    s = ""
    while True:
        n, r = divmod(n, 36)
        s = digits[r] + s
        if not n:
            return s


def normalize_ref(ref: str) -> tuple[str, str]:
    """来源 → (域名 + 路径，去掉末尾斜杠；h 或 o)。后台自己的页面跳来的不算来源。"""
    if not ref or "/admin" in ref:
        return "", ""
    try:
        u = urlparse(ref)
        if not u.hostname:
            raise ValueError
        return u.hostname + u.path.rstrip("/"), "h" if u.scheme == "https" else "o"
    except ValueError:
        return ref[:500], "o"


class BadVisit(Exception):
    pass


def _s(body: dict, key: str, limit: int = 500) -> str:
    v = body.get(key)
    return v[:limit] if isinstance(v, str) else ""


def _num(v, cast=float):
    try:
        return cast(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def create(conn, body: dict) -> dict:
    """前端渲染页面时记一条。body：id、host、path、query、referrer、ip、ua、language，cf（Cloudflare 给的地理信息）。"""
    try:
        vid = str(uuid.UUID(_s(body, "id")))
    except ValueError:
        raise BadVisit("id 要是 UUID")
    path = _s(body, "path", 1000) or "/"
    ua, ip = _s(body, "ua", 1000), _s(body, "ip", 100)
    cf = body.get("cf") if isinstance(body.get("cf"), dict) else {}
    ref, scheme = normalize_ref(_s(body, "referrer", 2000))
    parsed = parse_ua(ua)
    session = session_hash(ip, ua)
    seen = conn.execute("SELECT 1 FROM visits WHERE session = %s LIMIT 1", (session,)).fetchone()
    conn.execute(
        """INSERT INTO visits (id, created_at, host, path, query, ref, ref_scheme, session, first_visit, ip, country, region, city,
                               timezone, asn, as_org, colo, latitude, longitude, language, ua, browser, browser_version,
                               os, os_version, device_type, device_model)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (id) DO NOTHING""",
        (vid, now(), _s(body, "host", 200).lower(), path, _s(body, "query", 1000), ref, scheme, session, seen is None, ip,
         _s(cf, "country", 10), _s(cf, "region", 200), _s(cf, "city", 200), _s(cf, "timezone", 100),
         _num(cf.get("asn"), int), _s(cf, "asOrganization", 300), _s(cf, "colo", 10),
         _num(cf.get("latitude")), _num(cf.get("longitude")),
         _s(body, "language", 100).split(",")[0].split(";")[0].strip(), ua,
         parsed["browser"], parsed["browser_version"], parsed["os"], parsed["os_version"],
         parsed["device_type"], parsed["device_model"]),
    )
    conn.commit()
    return {"id": vid, "session": session}


MAX_IMPRESSIONS = 100
KIND = re.compile(r"^[a-z][a-z0-9_]{0,23}$")


def add_impressions(conn, body: dict) -> dict:
    """首页渲染（或「换一批」）时记下这一批选中展示的项目。body：visit_id（首页那次访问的编号）、host、via（load / refresh）、
    items（[{kind, id, label, href, section, variant}]，最多 100 个）、scope（换一批换的哪里：all 或栏目名；打开首页的不给）、
    visit（可选，首页那次访问本身，字段同 create：跟展示一起记，少发一个请求）。不在这里判断爬虫、也不要求那次访问已经记下（两条请求是并发发出的）：
    统计时跟 visits 连起来，访问不存在或是自动化浏览器的就不算。"""
    try:
        vid = str(uuid.UUID(_s(body, "visit_id")))
    except ValueError:
        raise BadVisit("visit_id 要是 UUID")
    via = _s(body, "via", 20) or "load"
    if via not in ("load", "refresh"):
        raise BadVisit("via 只能是 load 或 refresh")
    scope = _s(body, "scope", 30) if via == "refresh" else ""
    visit = body.get("visit")
    if visit is not None:
        if not isinstance(visit, dict) or _s(visit, "id").lower() != vid:
            raise BadVisit("visit 的 id 要跟 visit_id 一样")
        create(conn, visit)
    batch = str(uuid.uuid4())
    items = body.get("items")
    if not isinstance(items, list) or not items or len(items) > MAX_IMPRESSIONS:
        raise BadVisit(f"items 要是 1 到 {MAX_IMPRESSIONS} 个项目")
    host, t, rows = _s(body, "host", 200).lower(), now(), []
    for it in items:
        if not isinstance(it, dict) or not KIND.match(_s(it, "kind", 30)) or not _s(it, "id", 200):
            raise BadVisit("每个项目要有 kind（小写字母数字下划线）和 id")
        rows.append((t, host, vid, via, _s(it, "kind", 30), _s(it, "id", 200), _s(it, "label", 200), _s(it, "href", 500),
                     _s(it, "section", 30), _s(it, "variant", 100), scope, batch))
    conn.cursor().executemany(
        """INSERT INTO impressions (created_at, host, visit_id, via, kind, item_id, label, href, section, variant, scope, batch)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""", rows)
    conn.commit()
    return {"recorded": len(rows)}


def impression_stats(conn, q: dict, self_host: str) -> dict:
    """每个项目在时间范围内被首页选中展示的次数，和进入详情的次数：
    - impressions 展示次数（含「换一批」换出来的 refresh）、sessions 展示给了几个访客会话；
    - visits 进入详情：这一段时间里这个站对 href 这个地址的访问数（不论从哪来），from_home 其中来自首页的（来源是本站首页）。
    只算 self_host 这个站、不是自动化浏览器（visits.bot = 0）的访问对应的展示；点击同样排除自动化浏览器。
    时间范围 startTimestamp、endTimestamp 是 ISO，不给就是最近 7 天。"""
    def one(name, default=""):
        return (q.get(name) or [default])[-1]
    end = _parse(one("endTimestamp")) if one("endTimestamp") else now()
    start = _parse(one("startTimestamp")) if one("startTimestamp") else end - 7 * 86400
    rows = conn.execute(
        """SELECT i.kind, i.item_id, (ARRAY_AGG(i.label ORDER BY i.created_at DESC))[1] AS label,
                  (ARRAY_AGG(i.href ORDER BY i.created_at DESC))[1] AS href,
                  COUNT(*) AS impressions, COUNT(*) FILTER (WHERE i.via = 'refresh') AS refreshed,
                  COUNT(DISTINCT v.session) AS sessions
           FROM impressions i JOIN visits v ON v.id = i.visit_id
           WHERE i.created_at BETWEEN %s AND %s AND v.bot = 0 AND v.host = %s
           GROUP BY i.kind, i.item_id ORDER BY impressions DESC, i.kind, i.item_id LIMIT 1000""",
        (start, end, self_host)).fetchall()
    hrefs = [r["href"] for r in rows if r["href"]]
    clicks = {}
    if hrefs:
        for r in conn.execute(
            """SELECT path, COUNT(*) AS n, COUNT(*) FILTER (WHERE ref = %s) AS from_home FROM visits
               WHERE host = %s AND bot = 0 AND created_at BETWEEN %s AND %s AND path = ANY(%s) GROUP BY path""",
                (self_host, self_host, start, end, hrefs)).fetchall():
            clicks[r["path"]] = r
    variants: dict[tuple, dict] = {}
    for r in conn.execute(
        """SELECT i.kind, i.item_id, i.variant, COUNT(*) AS n FROM impressions i JOIN visits v ON v.id = i.visit_id
           WHERE i.created_at BETWEEN %s AND %s AND v.bot = 0 AND v.host = %s AND i.variant <> ''
           GROUP BY i.kind, i.item_id, i.variant""", (start, end, self_host)).fetchall():
        variants.setdefault((r["kind"], r["item_id"]), {})[r["variant"]] = r["n"]
    items = [{
        "variants": variants.get((r["kind"], r["item_id"]), {}),
        "kind": r["kind"], "id": r["item_id"], "label": r["label"], "href": r["href"],
        "impressions": r["impressions"], "refreshed": r["refreshed"], "sessions": r["sessions"],
        "visits": clicks.get(r["href"], {}).get("n", 0), "from_home": clicks.get(r["href"], {}).get("from_home", 0),
    } for r in rows]
    return {"from": _iso(start), "to": _iso(end), "items": items, "total": sum(i["impressions"] for i in items),
            **_refreshes(conn, start, end, self_host)}


RECENT_REFRESHES = 50


def _refreshes(conn, start: int, end: int, self_host: str) -> dict:
    """换一批：refreshes 是每个按钮（scope）被点了几次、几个访客会话；recent_refreshes 是最近的若干次，每次换出了哪些卡片。"""
    where = """FROM impressions i JOIN visits v ON v.id = i.visit_id
               WHERE i.via = 'refresh' AND i.batch IS NOT NULL AND i.created_at BETWEEN %s AND %s AND v.bot = 0 AND v.host = %s"""
    args = (start, end, self_host)
    counts = [dict(r) for r in conn.execute(
        f"SELECT i.scope, COUNT(DISTINCT i.batch) AS times, COUNT(DISTINCT v.session) AS sessions {where} GROUP BY i.scope ORDER BY times DESC, i.scope",
        args).fetchall()]
    recent: dict = {}
    for r in conn.execute(
        f"""SELECT i.batch, i.created_at, i.scope, i.kind, i.variant, i.label, i.item_id, i.href, v.session {where}
            AND i.batch IN (SELECT i.batch {where} GROUP BY i.batch ORDER BY MAX(i.id) DESC LIMIT {RECENT_REFRESHES})
            ORDER BY i.id""", args + args).fetchall():
        b = recent.setdefault(r["batch"], {"at": _iso(r["created_at"]), "scope": r["scope"], "session": r["session"], "cards": []})
        b["cards"].append({"kind": r["kind"], "variant": r["variant"], "label": r["label"] or r["item_id"], "href": r["href"]})
    return {"refreshes": counts, "recent_refreshes": list(recent.values())[::-1]}


def enrich(conn, vid: str, body: dict) -> bool:
    """页面上的脚本回报的，补进同一条。body：s（屏幕宽）、tp（触屏点数）、b（自动化浏览器代码）、t（标题）、d（停留秒数）。
    只认最近一天里记下的访问，旧编号拿来乱改改不动。返回有没有对上。"""
    try:
        vid = str(uuid.UUID(vid))
    except ValueError:
        raise BadVisit("id 要是 UUID")
    row = conn.execute("SELECT os, device_type FROM visits WHERE id = %s AND created_at >= %s",
                       (vid, now() - 86400)).fetchone()
    if not row:
        return False
    sets, args = [], []
    width, touch, bot = _num(body.get("s"), int), _num(body.get("tp"), int), _num(body.get("b"), int)
    if width is not None or touch is not None or bot is not None:
        sets.append("js = true")
    if width is not None and 0 < width < 100000:
        sets.append("width = %s"); args.append(width)
    if touch is not None and 0 <= touch < 1000:
        sets.append("touch = %s"); args.append(touch)
        # iPadOS 的 UA 跟 macOS 一样，只能靠触屏认出来（logflare 同样的处理）。
        if touch > 0 and row["os"] == "macOS" and row["device_type"] == "desktop":
            sets += ["device_type = 'tablet'", "device_model = 'iPad'", "os = 'iPadOS'"]
    if bot is not None and 0 < bot < 1000:
        sets.append("bot = %s"); args.append(bot)
    title = _s(body, "t", 300)
    if title:
        sets.append("title = %s"); args.append(title)
    duration = _num(body.get("d"), int)
    if duration is not None and 0 < duration <= 86400:
        sets.append("duration = %s"); args.append(duration)
    if sets:
        conn.execute(f"UPDATE visits SET {', '.join(sets)} WHERE id = %s", (*args, vid))
        conn.commit()
    return True


# ---- 统计 ----

SEARCH_ENGINES = ("google", "bing", "baidu", "yahoo", "duckduckgo", "yandex", "sogou", "ecosia", "naver", "seznam")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(ts * 1000) % 1000:03d}Z"


def _parse(s: str) -> float:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        raise BadVisit(f"时间认不出来：{s!r}")


def data_range(conn, host: str) -> dict:
    """这个站有数据的时间范围，按整点对齐成闭区间（logflare 的 minTimestamp / maxTimestamp）；没数据都是空串。"""
    r = conn.execute("SELECT MIN(created_at) AS a, MAX(created_at) AS b FROM visits WHERE host = %s AND bot = 0", (host,)).fetchone()
    if r["a"] is None:
        return {"minTs": "", "maxTs": ""}
    return {"minTs": _iso(r["a"] // 3600 * 3600), "maxTs": _iso(r["b"] // 3600 * 3600 + 3599.999)}


def _pct(rows: list[dict], key: str = "views") -> list[dict]:
    total = sum(r[key] for r in rows)
    return [dict(r, pct=round(r[key] / total * 100) if total else 0) for r in rows]


def _change(cur, prev) -> int:
    if not prev:
        return 100 if cur > 0 else 0
    return round((cur - prev) / prev * 100)


def stats(conn, q: dict, self_host: str) -> object:
    """self_host 是后台所在站点的主机名：只统计这个站的访问，也拿它判断哪些来源算站内。"""
    def one(name, default=""):
        return q.get(name, [default])[-1]

    self_host = self_host.lower()
    if not self_host:
        raise BadVisit("要给 selfHost（统计哪个站）")
    metric = one("metric", "overview")
    if metric == "range":
        return data_range(conn, self_host)
    start_ts, end_ts = _parse(one("startTimestamp")), _parse(one("endTimestamp"))
    # 闭区间，按整点对齐：起点退到整点，终点进到这个小时的最后一秒。
    start = int(start_ts // 3600 * 3600)
    end = int(end_ts // 3600 * 3600 + 3599)
    span = end_ts - start_ts
    daily = span >= 86400
    prev_start, prev_end = int(start_ts - span), start  # 上一段 [prev_start, prev_end)，跟这一段不重叠
    uv = one("countMode", "pv") == "uv"
    count = "COUNT(DISTINCT session)" if uv else "COUNT(*)"
    expand = one("expandName")
    sub = one("subDimension")
    # js=1：只算页面脚本回报过的访问（没被拦、也基本不是爬虫）。
    js = " AND js" if one("js") == "1" else ""
    where = f"created_at BETWEEN %s AND %s AND host = %s AND bot = 0{js}"
    rng = (start, end, self_host)

    def rows(sql, *args):
        return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def val(sql, *args):
        r = conn.execute(sql, args).fetchone()
        v = list(r.values())[0] if r else None
        return float(v) if v is not None else 0

    if metric == "overview":
        def period(a, b, closed=True):
            span_ = "created_at BETWEEN %s AND %s" if closed else "created_at >= %s AND created_at < %s"
            w = f"{span_} AND host = %s AND bot = 0{js}"
            args = (a, b, self_host)
            pv = val(f"SELECT COUNT(*) FROM visits WHERE {w}", *args)
            uvs = val(f"SELECT COUNT(DISTINCT session) FROM visits WHERE {w}", *args)
            visits = val(f"""SELECT COUNT(*) FROM (SELECT DISTINCT session, to_char(to_timestamp(created_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD')
                             FROM visits WHERE {w}) s""", *args)
            bounce = val(f"""SELECT ROUND(SUM(CASE WHEN n = 1 THEN 1 ELSE 0 END)::numeric / GREATEST(COUNT(*), 1) * 100)
                             FROM (SELECT session, COUNT(*) AS n FROM visits WHERE {w} GROUP BY session) s""", *args)
            dur = val(f"SELECT ROUND(AVG(duration)) FROM visits WHERE {w} AND duration > 0", *args)
            return pv, uvs, visits, bounce, dur

        pv, uvs, visits, bounce, dur = period(start, end)
        ppv, puv, pvisits, pbounce, pdur = period(prev_start, prev_end, closed=False)
        fmt = "YYYY-MM-DD" if daily else 'YYYY-MM-DD"T"HH24'
        chart = {r["t"]: r for r in rows(
            f"""SELECT to_char(to_timestamp(created_at) AT TIME ZONE 'UTC', '{fmt}') AS t, COUNT(*) AS pv, COUNT(DISTINCT session) AS uv
                FROM visits WHERE {where} GROUP BY t""", *rng)}
        series = []
        if daily:
            d = datetime.fromtimestamp(start, timezone.utc).date()
            last = datetime.fromtimestamp(end, timezone.utc).date()
            while d <= last:
                k = d.isoformat()
                series.append({"t": k, "pv": chart.get(k, {}).get("pv", 0), "uv": chart.get(k, {}).get("uv", 0)})
                d += timedelta(days=1)
        else:
            for h in range(start, end + 1, 3600):
                k = datetime.fromtimestamp(h, timezone.utc).strftime("%Y-%m-%dT%H")
                series.append({"t": k, "pv": chart.get(k, {}).get("pv", 0), "uv": chart.get(k, {}).get("uv", 0)})
        return {
            "metrics": [
                {"key": "visitors", "value": int(uvs), "change": _change(uvs, puv)},
                {"key": "visits", "value": int(visits), "change": _change(visits, pvisits)},
                {"key": "pageviews", "value": int(pv), "change": _change(pv, ppv)},
                {"key": "bounce", "value": round(bounce), "change": _change(bounce, pbounce), "unit": "%", "invertColor": True},
                {"key": "duration", "value": round(dur), "change": _change(dur, pdur), "unit": "s"},
            ],
            "chart": series,
            "granularity": "daily" if daily else "hourly",
        }

    if metric == "pages":
        return _pct(rows(f"""SELECT path, COALESCE(MAX(NULLIF(title, '')), '') AS title, {count} AS views
                             FROM visits WHERE {where} GROUP BY path ORDER BY views DESC, path LIMIT 50""", *rng))

    if metric in ("entry", "exit"):
        order = "ASC" if metric == "entry" else "DESC"
        return _pct(rows(f"""SELECT path, COALESCE(MAX(NULLIF(title, '')), '') AS title, COUNT(*) AS views
                             FROM (SELECT DISTINCT ON (session) path, title FROM visits WHERE {where}
                                   ORDER BY session, seq {order}) f
                             GROUP BY path ORDER BY views DESC, path LIMIT 30""", *rng))

    def ref_counts(extra="", *args):
        return rows(f"""SELECT ref, {count} AS views FROM visits WHERE {where}{extra}
                        GROUP BY ref ORDER BY views DESC, ref""", *rng, *args)

    def is_internal(domain):
        own = str(cfg("instance", "domain"))
        return domain == self_host or domain == own or domain.endswith("." + own)

    if metric == "domains":
        agg: dict[str, int] = {}
        for r in ref_counts(" AND ref <> ''"):
            d = r["ref"].split("/")[0] or r["ref"]
            agg[d] = agg.get(d, 0) + r["views"]
        return _pct([{"name": k, "views": v} for k, v in sorted(agg.items(), key=lambda x: -x[1])[:30]])

    if metric == "refs":
        return _pct([{"name": r["ref"], "views": r["views"]} for r in ref_counts(" AND ref <> ''")[:30]])

    if metric == "domain_detail":
        return [{"name": r["ref"], "views": r["views"]}
                for r in ref_counts(" AND ref <> '' AND ref LIKE %s", expand.replace("%", "") + "%")[:20]]

    if metric in ("channels", "channel_detail"):
        direct = organic = referral = internal = 0
        detail: dict[str, int] = {}
        for r in ref_counts():
            if not r["ref"]:
                direct += r["views"]
                continue
            d = r["ref"].split("/")[0]
            if is_internal(d):
                internal += r["views"]
            elif any(se in d for se in SEARCH_ENGINES):
                organic += r["views"]
                if expand == "Organic":
                    detail[d] = detail.get(d, 0) + r["views"]
            else:
                referral += r["views"]
                if expand == "Referral":
                    detail[d] = detail.get(d, 0) + r["views"]
        if metric == "channel_detail":
            return [{"name": k, "views": v} for k, v in sorted(detail.items(), key=lambda x: -x[1])[:20]]
        return [r for r in _pct([{"name": "Direct", "views": direct}, {"name": "Organic", "views": organic},
                                 {"name": "Referral", "views": referral}, {"name": "Internal", "views": internal}])
                if r["views"] > 0]

    if metric in ("browser_versions", "system_versions"):
        name_col, ver_col = ("browser", "browser_version") if metric == "browser_versions" else ("os", "os_version")
        return rows(f"""SELECT {ver_col} AS name, {count} AS views FROM visits WHERE {where} AND {name_col} = %s
                        GROUP BY {ver_col} ORDER BY views DESC, name LIMIT 20""", *rng, expand)

    if metric == "device_models":
        return rows(f"""SELECT COALESCE(NULLIF(device_model, ''), 'Unknown') AS name, {count} AS views
                        FROM visits WHERE {where} AND device_type = %s GROUP BY 1 ORDER BY views DESC, name LIMIT 20""",
                    *rng, expand)

    if metric == "location_cities":
        if sub == "isp":
            return rows(f"""SELECT COALESCE(NULLIF(as_org, ''), 'Unknown') AS name, 'AS' || COALESCE(MAX(asn)::text, '') AS tip,
                                   {count} AS views
                            FROM visits WHERE {where} AND country = %s GROUP BY 1 ORDER BY views DESC, name LIMIT 20""",
                        *rng, expand)
        if sub == "both":
            out = rows(f"""SELECT COALESCE(NULLIF(city, ''), 'Unknown') AS city, COALESCE(MAX(NULLIF(region, '')), '') AS region,
                                  COALESCE(NULLIF(as_org, ''), 'Unknown') AS isp, 'AS' || COALESCE(MAX(asn)::text, '') AS isp_tip,
                                  ROUND(AVG(latitude)::numeric, 4) AS lat, ROUND(AVG(longitude)::numeric, 4) AS lng,
                                  COUNT(*) AS views
                           FROM visits WHERE {where} AND country = %s GROUP BY 1, 3 ORDER BY views DESC, city LIMIT 20""",
                       *rng, expand)
            return [{"city": f"{r['city']}/{r['region']}" if r["region"] else r["city"],
                     "city_tip": f"{float(r['lat'])}, {float(r['lng'])}" if r["lat"] is not None and r["lng"] is not None else "",
                     "isp": r["isp"], "tip": r["isp_tip"], "views": r["views"]} for r in out]
        out = rows(f"""SELECT COALESCE(NULLIF(city, ''), 'Unknown') AS name, COALESCE(MAX(NULLIF(region, '')), '') AS region,
                              ROUND(AVG(latitude)::numeric, 4) AS lat, ROUND(AVG(longitude)::numeric, 4) AS lng, {count} AS views
                       FROM visits WHERE {where} AND country = %s GROUP BY 1 ORDER BY views DESC, name LIMIT 20""",
                   *rng, expand)
        return [{"name": f"{r['name']}/{r['region']}" if r["region"] else r["name"],
                 "tip": f"{float(r['lat'])}, {float(r['lng'])}" if r["lat"] is not None and r["lng"] is not None else "",
                 "views": r["views"]} for r in out]

    if metric == "utm":
        agg = {}
        for r in rows(f"SELECT query FROM visits WHERE {where} AND query LIKE %s", *rng, "%utm_%"):
            src = parse_qs(r["query"].lstrip("?")).get("utm_source", [""])[0]
            if src:
                agg[src] = agg.get(src, 0) + 1
        return [{"name": k, "views": v} for k, v in sorted(agg.items(), key=lambda x: -x[1])[:20]]

    def by(col, limit=20):
        return _pct(rows(f"""SELECT COALESCE(NULLIF({col}, ''), 'Unknown') AS name, {count} AS views
                             FROM visits WHERE {where} GROUP BY 1 ORDER BY views DESC, name LIMIT {limit}""", *rng))

    if metric == "browsers" or (metric == "env_system" and sub == "browsers"):
        return by("browser")
    if metric == "env_system" and sub == "os_browser":
        return _pct(rows(f"""SELECT COALESCE(NULLIF(os, ''), 'Unknown') || ' ' || os_version || ' · '
                                    || COALESCE(NULLIF(browser, ''), 'Unknown') || ' ' || browser_version AS name,
                                    COUNT(*) AS views
                             FROM visits WHERE {where} GROUP BY 1 ORDER BY views DESC, name LIMIT 30""", *rng))
    if metric in ("systems", "env_system"):
        return by("os")
    if metric == "devices":
        return by("device_type", 100)
    if metric == "languages":
        return by("language")
    if metric == "timezones":
        return by("timezone", 30)

    if metric == "locations":
        out = rows(f"""SELECT COALESCE(NULLIF(country, ''), 'Unknown') AS name, COUNT(*) AS pv, COUNT(DISTINCT session) AS uv
                       FROM visits WHERE {where} GROUP BY 1 ORDER BY {'uv' if uv else 'pv'} DESC, name LIMIT 30""", *rng)
        return _pct([dict(r, views=r["uv"] if uv else r["pv"]) for r in out])

    if metric == "heatmap":
        # 本周（浏览器本地时间，周日 0 点到周六 24 点）星期 × 小时的格子；tzOffset 是浏览器 getTimezoneOffset()，符号跟时差相反。
        offset = -int(_num(one("tzOffset", "0"), int) or 0) * 60
        local_now = datetime.fromtimestamp(now() + offset, timezone.utc)
        sunday = (local_now - timedelta(days=(local_now.weekday() + 1) % 7)).replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = int(sunday.timestamp()) - offset
        grid = [[0] * 24 for _ in range(7)]
        for r in rows(f"SELECT created_at FROM visits WHERE created_at BETWEEN %s AND %s AND host = %s AND bot = 0{js}",
                      week_start, week_start + 7 * 86400 - 1, self_host):
            t = datetime.fromtimestamp(r["created_at"] + offset, timezone.utc)
            grid[(t.weekday() + 1) % 7][t.hour] += 1
        return grid

    if metric == "sessions":
        page = max(1, int(_num(one("page", "1"), int) or 1))
        size = 20
        total = val(f"SELECT COUNT(DISTINCT session) FROM visits WHERE {where}", *rng)
        sessions = rows(f"""SELECT session, MIN(created_at) AS first_seen, MAX(created_at) AS last_seen, COUNT(*) AS page_count,
                                   MAX(duration) AS duration, MAX(device_type) AS device_type, MAX(device_model) AS device_model,
                                   MAX(country) AS country, MAX(region) AS region, MAX(city) AS city,
                                   MAX(latitude) AS lat, MAX(longitude) AS lng, MAX(as_org) AS as_org, MAX(asn) AS asn,
                                   MAX(timezone) AS timezone, MAX(language) AS language
                            FROM visits WHERE {where} GROUP BY session ORDER BY first_seen DESC LIMIT %s OFFSET %s""",
                        *rng, size, (page - 1) * size)
        if sessions:
            trails: dict[str, list] = {}
            for r in rows(f"""SELECT session, path, title, ref, browser, browser_version, os, os_version FROM visits
                              WHERE session = ANY(%s) AND {where} ORDER BY seq""",
                          [s["session"] for s in sessions], *rng):
                trails.setdefault(r["session"], []).append(r)
            for s in sessions:
                t = trails.get(s["session"], [])
                s["first_seen"], s["last_seen"] = _iso(s["first_seen"]), _iso(s["last_seen"])
                s["trail"] = [{"path": r["path"], "title": r["title"]} for r in t]
                first = t[0] if t else {}
                s["browser"], s["browser_ver"] = first.get("browser", ""), first.get("browser_version", "")
                s["os"], s["os_ver"] = first.get("os", ""), first.get("os_version", "")
                s["referrer"] = first.get("ref", "")
        return {"sessions": sessions, "total": int(total), "page": page, "pageSize": size}

    if metric == "sankey":
        # 每个会话前 6 步的页面流转：s<步>:<路径> → 下一步，走完的接「离开」，超过 6 步的接「截断」并记下后面的路径。
        max_steps = 6
        trans: dict[str, int] = {}
        tails: dict[str, list] = {}
        prev_session, step, prev_node, overflow = None, 0, None, None

        def flush():
            if not prev_node:
                return
            key = f"{prev_node}|||{'_trunc' if overflow else '_exit'}"
            trans[key] = trans.get(key, 0) + 1
            if overflow:
                tails.setdefault(prev_node, []).append(overflow)

        for r in rows(f"SELECT session, path FROM visits WHERE {where} ORDER BY session, seq LIMIT 10000", *rng):
            if r["session"] != prev_session:
                flush()
                prev_session, step, prev_node, overflow = r["session"], 0, None, None
            if step >= max_steps:
                overflow = (overflow or []) + [r["path"]]
                continue
            node = f"s{step}:{r['path']}"
            if prev_node and prev_node != node:
                key = f"{prev_node}|||{node}"
                trans[key] = trans.get(key, 0) + 1
            prev_node = node
            step += 1
        flush()
        links = sorted(({"from": k.split("|||")[0], "to": k.split("|||")[1], "flow": v} for k, v in trans.items()),
                       key=lambda x: -x["flow"])
        info = {node: [re.sub(r"^s[0-9]+:", "", node) + " → " + " → ".join(t) + " ⇥" for t in ts] for node, ts in tails.items()}
        return {"links": links[:80], "truncInfo": info}

    raise BadVisit(f"不认识的 metric：{metric}")


def encode(obj) -> str:
    """统计结果里有 numeric（Decimal），转成数字再出 JSON。"""
    return json.dumps(obj, ensure_ascii=False, default=float)
