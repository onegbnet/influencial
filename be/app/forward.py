"""把访问和首页展示转发给站外统计（所有者 2026-12-08 定的）：自托管的 Umami（ogn-analytics 容器）和 Google Analytics 4。

在接口进程里跑（只有它连得到站点库），页面上不加第三方脚本：站内统计本来就记全了，这里照着发一遍。
预览站、正式站分开：各自的站点库各发各的，Umami 是两个 website（config.json），GA4 是两个媒体资源（后台各填各的）。

发什么，跟站内统计同样的粒度：
- 每次访问（含点卡片打开的跳转页 /to/…）：一次页面浏览；脚本报了停留时长的带上。访客的 IP 原样发给两边（所有者定的），
  GA4 用它推地区（ip_override），Umami 用它推地区、认访客。
- 首页展示的每个项目（含「换一批」换出来的，via = refresh）：GA4 一次渲染一个 view_item_list，Umami 一个项目一个同名事件（它的事件装不下一串）；
  都带栏目和更细的类型（知乎的哪个池子……）。
- 每次换一批：两边都是一个 home_refresh 事件（换的哪里、几张卡片），跟它换出的卡片用同一个 batch 对上。
- 从首页点进某个项目：两边都是 select_item 事件（认法：来源是本站首页，地址是这个访客刚看到过的某个项目链到的地址）。
脚本认出的自动化浏览器不发。运营商、经纬度这些两边没有对应字段，不发。

什么时候发：访问记下 delay_seconds 以后（等脚本回报是不是自动化浏览器）；跑了脚本、还没报停留时长的最多再等到 wait_seconds。
发过的在行上记时间（visits / impressions 的 umami_at、ga4_at，0 是不用发），发失败的下一轮重试，超过 72 小时放弃（GA4 只收这么久以内的）。
只发开启以后的数据，开启时间记在站点库 kv 的 forward:<去向>:since；关掉再开从重新开启算起。

GA4 的衡量 ID 和 API secret 在后台「统计」的「站外转发」里填，按站点存在接口容器数据卷的 /data/creds/analytics.json（600），
不进库、不进仓库，secret 只进不出。其余设置在 config.json 的 analytics，现读。
"""

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import zlib

import store
from common import DATA, cfg, log, now, user_agent

TARGETS = ("umami", "ga4")
GA4_MAX_AGE = 72 * 3600
SESSION_GAP = 1800
MEASUREMENT_ID = re.compile(r"^G-[A-Z0-9]{4,20}$")
API_SECRET = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


class BadSetting(Exception):
    pass


class SendError(Exception):
    """retry 为真是对方暂时不行（连不上、5xx、429），这一轮不用再试别的行。"""

    def __init__(self, message: str, retry: bool):
        super().__init__(message)
        self.retry = retry


# ---- GA4 的凭据（按站点） ----

def _creds_file():
    return DATA / "creds" / "analytics.json"


def _load_creds() -> dict:
    try:
        return json.loads(_creds_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ga4_creds(site: str) -> dict:
    return _load_creds().get(site) or {}


_creds_lock = threading.Lock()


def set_ga4(site: str, measurement_id, api_secret) -> None:
    """两样都空是清掉；secret 空着是沿用已经填的（只换衡量 ID 时不用重填）。"""
    mid = (measurement_id or "").strip().upper() if isinstance(measurement_id, str) else ""
    secret = (api_secret or "").strip() if isinstance(api_secret, str) else ""
    with _creds_lock:
        data = _load_creds()
        if not mid and not secret:
            data.pop(site, None)
        else:
            secret = secret or (data.get(site) or {}).get("api_secret", "")
            if not MEASUREMENT_ID.match(mid):
                raise BadSetting("衡量 ID 要是 G- 开头的那一串")
            if not API_SECRET.match(secret):
                raise BadSetting("API secret 认不出来（只有字母、数字、- 和 _）")
            data[site] = {"measurement_id": mid, "api_secret": secret, "at": now()}
        path = _creds_file()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)


# ---- 设置 ----

def umami_website(site: str) -> str:
    return cfg("analytics", "umami")["websites"].get(site, "")


def configured(site: str, target: str) -> bool:
    if not cfg("analytics", "enabled"):
        return False
    return bool(umami_website(site)) if target == "umami" else bool(ga4_creds(site))


def _post(url: str, payload) -> bytes:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": user_agent()})
    try:
        with urllib.request.urlopen(req, timeout=cfg("analytics", "timeout_seconds")) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise SendError(f"HTTP {e.code}", retry=e.code >= 500 or e.code == 429)
    except OSError as e:
        # 异常的文字里可能带着请求地址（GA4 的地址里有 secret），只留类型。
        raise SendError(f"连不上（{type(getattr(e, 'reason', e)).__name__}）", retry=True)


# ---- 公共的取数 ----

def referrer_url(v: dict) -> str:
    ref = v["ref"]
    if not ref or "://" in ref:
        return ref
    return ("https://" if v["ref_scheme"] == "h" else "http://") + ref


def session_start(conn, v: dict) -> int:
    """这次访问所在会话的开始时间：同一个访客往前数，相邻两次访问隔不到 30 分钟算同一个会话。"""
    start = v["created_at"]
    for r in conn.execute(
            "SELECT created_at FROM visits WHERE session = %s AND created_at <= %s AND created_at > %s ORDER BY created_at DESC",
            (v["session"], start, start - 86400)).fetchall():
        if start - r["created_at"] > SESSION_GAP:
            break
        start = r["created_at"]
    return start


def clicked_item(conn, v: dict) -> dict | None:
    """这次访问是不是从首页点了某个项目：是的话返回那个项目。"""
    if v["ref"] != v["host"] or v["path"] == "/":
        return None
    return conn.execute(
        """SELECT i.kind, i.item_id, i.label, i.href, i.section, i.variant FROM impressions i JOIN visits h ON h.id = i.visit_id
           WHERE h.session = %s AND i.host = %s AND i.href = %s AND i.created_at <= %s AND i.created_at > %s
           ORDER BY i.created_at DESC LIMIT 1""",
        (v["session"], v["host"], v["path"], v["created_at"], v["created_at"] - 86400)).fetchone()


# ---- Umami ----
# 事件名跟 GA4 的一样（所有者 2026-12-09 要的）：GA4 的报表认它规定的名字，Umami 不挑。

def umami_payload(site: str, v: dict, at: int, name: str = "", data: dict | None = None, path: str | None = None) -> dict:
    p = {
        "website": umami_website(site),
        "hostname": v["host"],
        "url": path if path is not None else v["path"] + v["query"],
        "referrer": referrer_url(v),
        "title": v["title"],
        "language": v["language"],
        "ip": v["ip"],
        "userAgent": v["ua"],
        "timestamp": at,
    }
    # iPad 的 user_agent() 跟 Mac 一样，站内靠触屏认出来的，照着告诉 Umami。
    if v["device_type"] == "tablet":
        p["device"] = "tablet"
    if name:
        p["name"], p["data"] = name, data or {}
    return {"type": "event", "payload": p}


def umami_send(events: list[dict]) -> set[int]:
    """返回没收下的那几个的下标。"""
    raw = _post(cfg("analytics", "umami")["url"].rstrip("/") + "/api/batch", events)
    try:
        out = json.loads(raw)
        if not out.get("errors"):
            return set()
        return {int(d["index"]) for d in out["details"]}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SendError("Umami 的回应认不出来", retry=False)


def umami_visit(conn, site: str, v: dict) -> None:
    events = [umami_payload(site, v, v["created_at"])]
    item = clicked_item(conn, v)
    if item:
        events.append(umami_payload(site, v, v["created_at"], "select_item", _umami_item(item), path="/"))
    if v["duration"]:
        # Umami 按事件时间算停留，离开时刻补一个事件，时长才对得上。
        events.append(umami_payload(site, v, v["created_at"] + v["duration"], "leave", {"seconds": v["duration"]}))
    conn.commit()
    if umami_send(events):
        raise SendError("Umami 没收下", retry=False)


def _umami_item(i: dict) -> dict:
    return {"kind": i["kind"], "item": f"{i['kind']}:{i['item_id']}", "label": i["label"], "href": i["href"],
            "section": i["section"], "variant": i["variant"],
            # Umami 的「属性」页一次只能按一个属性分，种类和细分类型另给一个合起来的。
            "type": f"{i['kind']}/{i['variant']}" if i["variant"] else i["kind"]}


# ---- GA4 ----

def ga4_client_id(session: str) -> str:
    """GA4 要「数字.数字」的访客号：从会话哈希换算，同一个访客得到同一个号。"""
    return f"{int(session, 36)}.{zlib.crc32(session.encode())}"


def ga4_body(conn, v: dict, at: int, events: list[dict]) -> dict:
    sid = str(session_start(conn, v))
    device = {k: val for k, val in {
        "category": v["device_type"], "language": v["language"].lower(), "operating_system": v["os"],
        "operating_system_version": v["os_version"], "browser_version": v["browser_version"],
        # 给了 device 就必须有 browser 和 model（校验接口要求的），桌面设备没有型号，认不出的按 GA 自己的写法填。
        "browser": v["browser"] or "(not set)", "model": v["device_model"] or "(not set)",
    }.items() if val}
    for e in events:
        e["params"] = {"session_id": sid, "engagement_time_msec": 1, **e["params"]}
    body = {"client_id": ga4_client_id(v["session"]), "timestamp_micros": at * 1_000_000, "device": device, "events": events}
    if v["ip"]:
        body["ip_override"] = v["ip"]
    return body


def clip(s: str, limit: int) -> str:
    """GA4 的长度上限按 UTF-8 字节算（一个汉字 3 字节），超了整条不合格；按字节截、不切坏字。"""
    return s.encode()[:limit].decode(errors="ignore")


def ga4_text(s: str, limit: int) -> str:
    """标题、项目名：GA4 把能当数字读的字符串（照片标题「2019」这类）当成类型不对，前面加个 #。"""
    t = s.strip()
    try:
        int(t, 16) if t.lower().startswith("0x") else float(t)
        t = f"#{t}"
    except ValueError:
        t = s
    return clip(t, limit)


def _ga4_page(v: dict) -> dict:
    p = {"page_location": clip(f"https://{v['host']}{v['path']}{v['query']}", 1000)}
    if v["ref"]:
        p["page_referrer"] = clip(referrer_url(v), 420)
    if v["title"]:
        p["page_title"] = ga4_text(v["title"], 256)
    return p


def _ga4_item(i: dict, index: int) -> dict:
    item = {"item_id": clip(f"{i['kind']}:{i['item_id']}", 100), "item_name": ga4_text(i["label"] or i["item_id"], 100),
            "item_category": i["kind"], "index": index}
    if i["section"]:
        item["item_category2"] = i["section"]
    if i["variant"]:
        item["item_variant"] = ga4_text(i["variant"], 100)
    return item


def ga4_visit_body(conn, v: dict) -> dict:
    page = _ga4_page(v)
    view = {"name": "page_view", "params": dict(page)}
    if v["duration"]:
        view["params"]["engagement_time_msec"] = v["duration"] * 1000
    events = [view]
    item = clicked_item(conn, v)
    if item:
        # 页面标题在 page_view 里许 256 字节、别的事件只许 100，select_item 不带它。
        events.append({"name": "select_item", "params": {"page_location": page["page_location"], "item_list_id": "home",
                                                        "items": [_ga4_item(item, 0)]}})
    return ga4_body(conn, v, v["created_at"], events)


def ga4_list_body(conn, v: dict, rows: list[dict]) -> dict:
    first = rows[0]
    page = f"https://{v['host']}/"
    params = {"page_location": page, "item_list_id": "home", "via": first["via"], "items": [_ga4_item(r, n) for n, r in enumerate(rows)]}
    events = [{"name": "view_item_list", "params": params}]
    if first["via"] == "refresh":
        more = {"scope": first["scope"], "batch": str(first["batch"])} if first["batch"] else {}
        params.update(more)
        events.insert(0, {"name": "home_refresh", "params": {"page_location": page, "card_count": len(rows), **more}})
    return ga4_body(conn, v, first["created_at"], events)


def card_list(rows: list[dict], limit: int = 500) -> dict:
    """换出的卡片清单。一个属性的值最多 500 字符，整页换一批放不下，接着放 cards_2、cards_3……，不从中间切开一张。"""
    parts = [""]
    for r in rows:
        card = f"{r['kind']}{'/' + r['variant'] if r['variant'] else ''}:{r['item_id']}"[:limit]
        joined = f"{parts[-1]}, {card}" if parts[-1] else card
        if len(joined) > limit:
            parts.append(card)
        else:
            parts[-1] = joined
    return {"cards" if n == 0 else f"cards_{n + 1}": part for n, part in enumerate(parts)}


def umami_list_events(site: str, v: dict, rows: list[dict]) -> list[dict]:
    """一次渲染记下的卡片：换一批的先发一个 home_refresh（换的哪里、换出了什么），再是每张卡片一个 view_item_list；同一次的 batch 相同。"""
    first = rows[0]
    batch = str(first["batch"] or "")
    events = []
    if first["via"] == "refresh":
        events.append(umami_payload(site, v, first["created_at"], "home_refresh",
                                    {"scope": first["scope"], "batch": batch, "card_count": len(rows), **card_list(rows)}, path="/"))
    for r in rows:
        data = {**_umami_item(r), "via": r["via"], "scope": r["scope"], "batch": batch}
        events.append(umami_payload(site, v, r["created_at"], "view_item_list", data, path="/"))
    return events


def _ga4_url(site: str, endpoint: str = "collect_url") -> str:
    c = ga4_creds(site)
    return f"{cfg('analytics', 'ga4')[endpoint]}?measurement_id={c['measurement_id']}&api_secret={c['api_secret']}"


def ga4_send(site: str, conn, body: dict) -> None:
    conn.commit()
    _post(_ga4_url(site), body)


def ga4_check(site: str, conn) -> list[str]:
    """拿最近一次访问（和那次的展示）过一遍 GA4 的校验接口，返回它挑出的毛病。它只查格式，不记数据、也不核对 secret。"""
    if not ga4_creds(site):
        raise BadSetting("还没填衡量 ID 和 API secret")
    v = conn.execute("SELECT * FROM visits WHERE bot = 0 ORDER BY seq DESC LIMIT 1").fetchone()
    if not v:
        raise BadSetting("站内还没有访问记录，打开一次首页再来")
    bodies = [ga4_visit_body(conn, v)]
    rows = conn.execute(
        """SELECT * FROM impressions WHERE visit_id = (SELECT i.visit_id FROM impressions i ORDER BY i.id DESC LIMIT 1)
           AND via = 'load' ORDER BY id""").fetchall()
    if rows:
        home = conn.execute("SELECT * FROM visits WHERE id = %s", (rows[0]["visit_id"],)).fetchone()
        if home:
            bodies.append(ga4_list_body(conn, home, rows))
    again = conn.execute(
        "SELECT * FROM impressions WHERE batch = (SELECT batch FROM impressions WHERE via = 'refresh' ORDER BY id DESC LIMIT 1) ORDER BY id").fetchall()
    if again:
        home = conn.execute("SELECT * FROM visits WHERE id = %s", (again[0]["visit_id"],)).fetchone()
        if home:
            bodies.append(ga4_list_body(conn, home, again))
    messages = []
    for body in bodies:
        # 校验接口按现在的时间收。
        body["timestamp_micros"] = now() * 1_000_000
        body["validation_behavior"] = "ENFORCE_RECOMMENDATIONS"
        conn.commit()
        try:
            out = json.loads(_post(_ga4_url(site, "debug_url"), body))
        except ValueError:
            raise SendError("校验接口的回应认不出来", retry=False)
        messages += [f"{m.get('fieldPath', '')} {m.get('description', '')}".strip() for m in out.get("validationMessages", [])]
    return messages


# ---- 一轮 ----

def _since(conn, target: str) -> int:
    key = f"forward:{target}:since"
    v = store.kv_get(conn, key)
    if v is None:
        v = now()
        store.kv_set(conn, key, v)
        conn.commit()
    return int(v)


def _mark(conn, table: str, col: str, ids: list, at: int) -> None:
    conn.execute(f"UPDATE {table} SET {col} = %s WHERE id = ANY(%s)", (at, ids))
    conn.commit()


def run_target(conn, site: str, target: str) -> tuple[int, str]:
    """发这个站点到时候的数据给一个去向。返回（发出去几条记录，最后一个错误；没错是空串）。"""
    col = f"{target}_at"  # 只会是 TARGETS 里的两个名字
    since, t = _since(conn, target), now()
    delay, wait, limit = cfg("analytics", "delay_seconds"), cfg("analytics", "wait_seconds"), cfg("analytics", "batch")
    # 不用发的：自动化浏览器、过期的、等了很久也没有对应访问的展示。
    for table in ("visits", "impressions"):
        conn.execute(f"UPDATE {table} SET {col} = 0 WHERE {col} IS NULL AND created_at >= %s AND created_at < %s",
                     (since, t - GA4_MAX_AGE))
    conn.execute(f"UPDATE visits SET {col} = 0 WHERE {col} IS NULL AND created_at >= %s AND created_at <= %s AND bot > 0",
                 (since, t - delay))
    conn.execute(f"""UPDATE impressions i SET {col} = 0 WHERE i.{col} IS NULL AND i.created_at >= %s AND i.created_at <= %s
                     AND EXISTS (SELECT 1 FROM visits v WHERE v.id = i.visit_id AND v.bot > 0)""", (since, t - delay))
    conn.execute(f"""UPDATE impressions i SET {col} = 0 WHERE i.{col} IS NULL AND i.created_at >= %s AND i.created_at <= %s
                     AND NOT EXISTS (SELECT 1 FROM visits v WHERE v.id = i.visit_id)""", (since, t - wait))
    conn.commit()
    sent, error = 0, ""

    def attempt(table: str, ids: list, send) -> bool:
        """发一批并记下；返回这一轮还要不要接着发。"""
        nonlocal sent, error
        try:
            send()
        except SendError as e:
            conn.rollback()
            error = str(e)
            return not e.retry
        _mark(conn, table, col, ids, now())
        sent += len(ids)
        return True

    visit_rows = conn.execute(
        f"""SELECT * FROM visits WHERE {col} IS NULL AND created_at >= %s AND created_at <= %s AND bot = 0
            AND (duration > 0 OR NOT js OR created_at <= %s) ORDER BY seq LIMIT %s""",
        (since, t - delay, t - wait, limit)).fetchall()
    for v in visit_rows:
        if target == "umami":
            send = lambda v=v: umami_visit(conn, site, v)
        else:
            send = lambda v=v: ga4_send(site, conn, ga4_visit_body(conn, v))
        if not attempt("visits", [v["id"]], send):
            return sent, error

    rows = conn.execute(
        f"""SELECT i.* FROM impressions i JOIN visits v ON v.id = i.visit_id AND v.bot = 0
            WHERE i.{col} IS NULL AND i.created_at >= %s AND i.created_at <= %s ORDER BY i.id LIMIT %s""",
        (since, t - delay, limit)).fetchall()
    batches: dict = {}
    for r in rows:
        batches.setdefault(r["batch"] or (r["visit_id"], r["via"], r["created_at"]), []).append(r)
    groups = list(batches.values())
    # 取满了上限时最后一批可能只取到一半，留到下一轮整批发，免得一次换一批报成两次。
    if len(rows) == limit and len(groups) > 1:
        groups.pop()
    for group in groups:
        v = conn.execute("SELECT * FROM visits WHERE id = %s", (group[0]["visit_id"],)).fetchone()
        ids = [r["id"] for r in group]
        if target == "umami":
            def send(v=v, group=group):
                conn.commit()
                if umami_send(umami_list_events(site, v, group)):
                    raise SendError("Umami 没收下", retry=False)
        else:
            send = lambda v=v, group=group: ga4_send(site, conn, ga4_list_body(conn, v, group))
        if not attempt("impressions", ids, send):
            break
    return sent, error


def run_site(site: str) -> None:
    with store.connect_site(site) as conn:
        for target in TARGETS:
            if not configured(site, target):
                store.kv_del(conn, f"forward:{target}:since")
                conn.commit()
                continue
            sent, error = run_target(conn, site, target)
            key = f"forward:{target}:status"
            old = json.loads(store.kv_get(conn, key) or "{}")
            if error and error != old.get("error"):
                log(f"forward: {site} → {target} 没发出去：{error}")
            status = {"at": now(), "error": error, "last_sent_at": now() if sent else old.get("last_sent_at"),
                      "total": old.get("total", 0) + sent}
            store.kv_set(conn, key, json.dumps(status, ensure_ascii=False))
            conn.commit()


def status(conn, site: str) -> dict:
    """后台「站外转发」页要的现状。secret 不给出去。"""
    out = {"enabled": bool(cfg("analytics", "enabled")), "targets": {}}
    for target in TARGETS:
        col = f"{target}_at"
        since = store.kv_get(conn, f"forward:{target}:since")
        pending = 0
        if since is not None:
            for table in ("visits", "impressions"):
                pending += conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {col} IS NULL AND created_at >= %s",
                                        (int(since),)).fetchone()["n"]
        out["targets"][target] = {
            "configured": configured(site, target), "since": int(since) if since is not None else None, "pending": pending,
            **json.loads(store.kv_get(conn, f"forward:{target}:status") or "{}"),
        }
    c = ga4_creds(site)
    out["targets"]["ga4"].update(measurement_id=c.get("measurement_id", ""), set_at=c.get("at"))
    out["targets"]["umami"]["website"] = umami_website(site)
    return out


def _loop() -> None:
    last_error: dict[str, str] = {}
    while True:
        try:
            every = cfg("analytics", "every_seconds")
            if cfg("analytics", "enabled"):
                for site in store.SITES:
                    if not store.has_site(site):
                        continue
                    try:
                        run_site(site)
                        last_error.pop(site, None)
                    except Exception as e:
                        if last_error.get(site) != repr(e):
                            log(f"forward: {site} 这一轮出错 {e!r}"[:300])
                            last_error[site] = repr(e)
        except Exception as e:
            log(f"forward: 出错 {e!r}"[:300])
            every = 60
        time.sleep(every)


def start() -> None:
    threading.Thread(target=_loop, name="forward", daemon=True).start()
