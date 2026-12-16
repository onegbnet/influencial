"""对外的 HTTP API，给 Cloudflare 上的前端前端调用。接口约定见 be/README.md「API」一节。

读接口（GET）的鉴权是 `Authorization: Bearer <读令牌>`；/v1/admin/ 下的接口（后台的设置、访问统计，
统计里有访客的原始 IP）不论读写都只认管理令牌，读令牌碰不到。每个站点一对令牌（TOKENS）：正式站的
INFLUENCIAL_API_TOKEN / INFLUENCIAL_ADMIN_TOKEN，预览站的 INFLUENCIAL_PREVIEW_API_TOKEN / INFLUENCIAL_PREVIEW_ADMIN_TOKEN。内容和抓取任务的状态
一律读数据源库；访问统计、后台设置读写令牌所属站点自己的库（store.py），那个站点的库还没配就回 503，不退回去用别的库。
令牌都由 运维 放进凭证文件，每次请求都现读，换令牌不用重启。
没配令牌时除健康检查外一律拒绝，不会因为漏配就变成公开接口或谁都能写。
后台的「凭据」（/v1/admin/creds、/v1/admin/login/bilibili）只转给抓取进程的内网接口（inbox.py），凭据只落在抓取进程那边，
这里不存、不记值；两个站点的后台都能填（都是所有者的，都上了锁），填的是同一个抓取进程的凭据。
网站上的对话框（chat.py）也走管理令牌：访客的消息由前端的服务端转过来（访客自己碰不到这里），这里存进站点库、
经抓取进程的机器人转给所有者；对话里有访客的原话和 IP，所以读也只认管理令牌。
"""

import shutil
import base64
import hashlib
import hmac
import json
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

import chat
import home
import items
import vocab
import selection
import verify
import piwigo
import inhouse
import inhouse_api
import store
import thoughts
import visits
import forward
from common import cfg, load_secrets, log, now

PORT = 8080
MAX_LIMIT = 500
# 写接口的请求体上限：后台提交的最大一份是思想栏的知乎摘录（整张表，最多 300 条、每条不过 thoughts.max_chars 个字）。
MAX_BODY = 1 << 20
# 最新池、最火池前端要取完整的候选（加权随机算法在候选里再挑），所以一次能给到 1000 条。
MAX_RANDOM = 1000
TYPES = ("answer", "article", "pin", "zvideo", "question")
# 排序名 → (列, 方向)。翻页用 (列, id) 做游标，同值的条目也不会漏或重。
ORDERS = {
    "newest": ("created_at", "DESC"),
    "oldest": ("created_at", "ASC"),
    "most_liked": ("like_count", "DESC"),
}
# 「最火」的分数是几个互动数的加权和，权重在 config.json 的 zhihu.hot_weights 里（所有者定的：赞同 : 收藏 = 1 : 20）。
# 只给可加权的维度名，SQL 里用的列名在这里查，不直接拼设置里的字符串。
HOT_COLS = {
    "zhihu": {"likes": "like_count", "favorites": "favorite_count", "comments": "comment_count"},
}
# 站点 → (读令牌, 管理令牌) 在凭证文件里的名字。
TOKENS = {
    "prod": ("INFLUENCIAL_API_TOKEN", "INFLUENCIAL_ADMIN_TOKEN"),
    "preview": ("INFLUENCIAL_PREVIEW_API_TOKEN", "INFLUENCIAL_PREVIEW_ADMIN_TOKEN"),
}
# 收 hi@ 邮件的 Worker（仓库的 mail/）用的令牌在凭证文件里的名字：只能交信，跟站点的令牌分开。
MAIL_TOKEN = "INFLUENCIAL_MAIL_TOKEN"
LIST_COLS = ("id, url, content_type, title, summary, created_at, like_count, comment_count, favorite_count, "
             "last_seen_at, body IS NOT NULL AS has_body")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


def iso(ts: int | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _gone_before(conn) -> int:
    return int(store.kv_get(conn, "zhihu:last_full_list_at", "0"))


def _item(row: dict, gone_before: int) -> dict:
    return {
        "id": row["id"],
        "type": row["content_type"],
        "url": row["url"],
        "title": row["title"],
        "summary": row["summary"],
        "created_at": iso(row["created_at"]),
        "like_count": row["like_count"],
        "comment_count": row["comment_count"],
        "favorite_count": row["favorite_count"],
        "has_body": row["has_body"],
        "gone": row["last_seen_at"] < gone_before,
    }


def _one(q: dict, name: str, default: str) -> str:
    return q.get(name, [default])[-1]


def _encode_cursor(order: str, value, row_id: str) -> str:
    return base64.urlsafe_b64encode(json.dumps([order, value, row_id]).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str, order: str) -> tuple:
    try:
        o, value, row_id = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, TypeError):
        raise ApiError(400, "bad_cursor")
    if o != order:
        raise ApiError(400, "bad_cursor", "游标是另一种排序下拿到的")
    return value, row_id


def _types(q: dict) -> list[str]:
    types = [t for v in q.get("type", []) for t in v.split(",") if t]
    if any(t not in TYPES for t in types):
        raise ApiError(400, "bad_type", f"type 只能是 {', '.join(TYPES)}")
    return types


def list_contents(conn, q: dict) -> dict:
    types = _types(q)
    try:
        limit = int(_one(q, "limit", "50"))
    except ValueError:
        raise ApiError(400, "bad_limit")
    if not 1 <= limit <= MAX_LIMIT:
        raise ApiError(400, "bad_limit", f"limit 在 1 到 {MAX_LIMIT} 之间")
    order = _one(q, "order", "newest")
    if order not in ORDERS:
        raise ApiError(400, "bad_order", f"order 只能是 {', '.join(ORDERS)}")
    col, direction = ORDERS[order]

    gone_before = _gone_before(conn)
    where, params = [], []
    if types:
        where.append("content_type = ANY(%s)")
        params.append(types)
    if _one(q, "include_gone", "0") != "1":
        where.append("last_seen_at >= %s")
        params.append(gone_before)
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM zhihu_contents" + (" WHERE " + " AND ".join(where) if where else ""), params
    ).fetchone()["n"]

    cursor = _one(q, "cursor", "")
    if cursor:
        value, row_id = _decode_cursor(cursor, order)
        where.append(f"({col}, id) {'<' if direction == 'DESC' else '>'} (%s, %s)")
        params += [value, row_id]
    rows = conn.execute(
        f"SELECT {LIST_COLS} FROM zhihu_contents"
        + (" WHERE " + " AND ".join(where) if where else "")
        + f" ORDER BY {col} {direction}, id {direction} LIMIT %s",
        params + [limit + 1],
    ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [_item(r, gone_before) for r in rows],
        "next_cursor": _encode_cursor(order, rows[-1][col], rows[-1]["id"]) if more else None,
        "total": total,
    }


def _int_param(q: dict, name: str, default: str, lo: int, hi: int) -> int:
    try:
        v = int(_one(q, name, default))
    except ValueError:
        raise ApiError(400, f"bad_{name}")
    if not lo <= v <= hi:
        raise ApiError(400, f"bad_{name}", f"{name} 在 {lo} 到 {hi} 之间")
    return v


def _num(x) -> int | float:
    """分数在库里是 numeric（权重可以带小数），整数就给整数，JSON 里好看些。"""
    f = float(x)
    return int(f) if f.is_integer() else f


def hot_score(source: str = "zhihu") -> str:
    """按 config.json 里这个数据源的权重拼「最火」分数的 SQL 表达式。权重只认数字，维度名只认 HOT_COLS 里的。"""
    weights = cfg(source, "hot_weights")
    cols = HOT_COLS[source]
    terms = []
    for dim, w in weights.items():
        if dim not in cols or not isinstance(w, (int, float)) or isinstance(w, bool):
            raise ValueError(f"{source}.hot_weights 里有不认识的项：{dim}={w!r}")
        terms.append(f"{float(w)!r} * {cols[dim]}")
    if not terms:
        raise ValueError(f"{source}.hot_weights 是空的")
    return "(" + " + ".join(terms) + ")"


def get_content(conn, content_type: str, token: str) -> dict:
    row = conn.execute(
        f"SELECT {LIST_COLS}, body, body_fetched_at FROM zhihu_contents WHERE id = %s",
        (f"{content_type}:{token}",),
    ).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    out = _item(row, _gone_before(conn))
    out["body"] = row["body"]
    out["body_fetched_at"] = iso(row["body_fetched_at"])
    return out


ANSWER_TOKEN = re.compile(r"^\d{1,20}$")
ADMIN_ANSWERS_ORDERS = ("hot", "newest", "random")
RANDOM_SEED = re.compile(r"^\d{1,12}$")


def _saved_thoughts(sconn) -> list[dict]:
    """这个站点保存的知乎摘录（thoughts.py），按加进来的先后。两种：摘一段的 {"answer": 回答号, "text": 原文里那一段, "added_at": 秒}，
    全文选录的 {"answer": 回答号, "full": true, "added_at": 秒}（不存文字，按原文现取）。"""
    saved = store.kv_get(sconn, thoughts.KEY)
    return json.loads(saved) if saved is not None else []


def _thought_key(e: dict) -> tuple:
    """同一篇回答的同一段（或同一篇的全文选录）只能有一条，按这个认。"""
    return (e["answer"], None) if e.get("full") else (e["answer"], e["text"])


def _thought_items(conn, sconn) -> list[dict]:
    """每条摘录加上它那篇回答的标题、地址、发布时间和状况 state：ok 是首页放；gone 是回答在知乎上删了或不公开了；
    not_found 是原文里找不到这一段了（全文选录的是原文里没有文字）；missing 是数据源里没有这篇回答。后三种首页都不放。
    full 是全文选录，text 是这时候的整篇原文。"""
    saved = _saved_thoughts(sconn)
    ids = sorted({f"answer:{e['answer']}" for e in saved})
    rows = {r["id"]: r for r in conn.execute(
        f"SELECT {LIST_COLS}, body FROM zhihu_contents WHERE id = ANY(%s)", (ids,)).fetchall()} if ids else {}
    gone_before = _gone_before(conn)
    out = []
    for e in saved:
        r = rows.get(f"answer:{e['answer']}")
        full = bool(e.get("full"))
        text = (thoughts.full_text(r["body"]) if r and r["body"] is not None else "") if full else e["text"]
        item = {"id": f"answer:{e['answer']}", "answer": e["answer"], "full": full, "text": text, "added_at": iso(e.get("added_at")),
                "title": r["title"] if r else "", "url": r["url"] if r else f"https://www.zhihu.com/answer/{e['answer']}",
                "created_at": iso(r["created_at"]) if r else None}
        if not r:
            item["state"] = "missing"
        elif r["last_seen_at"] < gone_before:
            item["state"] = "gone"
        elif r["body"] is None or not text or (not full and not thoughts.verbatim(r["body"], text)):
            item["state"] = "not_found"
        else:
            item["state"] = "ok"
        out.append(item)
    return out


def zhihu_thoughts(conn, sconn) -> dict:
    """首页思想栏用的知乎摘录：只给现在能放的（state 是 ok 的），text 里段落之间是换行。"""
    return {"items": [{k: v for k, v in it.items() if k not in ("state", "added_at")}
                      for it in _thought_items(conn, sconn) if it["state"] == "ok"]}


def set_zhihu_thoughts(conn, sconn, body: dict) -> dict:
    """后台保存知乎摘录（整张换掉）：body 是 {"items": [条目, …]}，按加进来的先后；条目是摘一段的 {"answer": 回答号, "text": 摘录}
    或全文选录的 {"answer": 回答号, "full": true}。跟已经存着的一模一样的条目原样留下；新加的、改过的要核：是数据源里的回答、
    取到了全文；摘一段的要是原文里连续的一段（thoughts.locate，空格和换行不算），存原文里那一段；全文选录的原文里要有文字。
    两种都最多 thoughts.max_chars() 个字（全文选录按整篇算）。同一篇回答的同一段、同一篇的全文选录都只能有一条。"""
    items = body.get("items")
    if not isinstance(items, list) or len(items) > thoughts.MAX_ITEMS:
        raise ApiError(400, "bad_items", f"items 要是摘录的列表，最多 {thoughts.MAX_ITEMS} 条")
    old = {_thought_key(e): e for e in _saved_thoughts(sconn)}
    # 后台每次只加或改一条，核不过的就是那一条，所以报错不说第几条（列表是整张发来的，说了反而对不上页面）。
    out, seen = [], set()
    for n, it in enumerate(items, 1):
        answer = it.get("answer") if isinstance(it, dict) else None
        full = isinstance(it, dict) and it.get("full") is True
        text = None if full else (it.get("text") if isinstance(it, dict) else None)
        if not (isinstance(answer, str) and ANSWER_TOKEN.match(answer) and (full or isinstance(text, str))):
            raise ApiError(400, "bad_items", f"第 {n} 条要有 answer（回答号），和 text（摘录）或 full: true（全文选录）")
        key = (answer, None) if full else (answer, text)
        if key in old:
            e = old[key]
        else:
            row = conn.execute(
                "SELECT body FROM zhihu_contents WHERE id = %s", (f"answer:{answer}",)).fetchone()
            if not row:
                raise ApiError(400, "unknown_answer", f"数据源里没有这篇回答（{answer}）")
            if row["body"] is None:
                raise ApiError(400, "no_body", "这篇回答还没取到全文，取到之前不能选")
            if full:
                whole = thoughts.full_text(row["body"])
                if not whole:
                    raise ApiError(400, "no_text", "这篇回答里没有文字（只有图片或视频），没法全文选录")
                if len(whole) > thoughts.max_chars():
                    raise ApiError(400, "too_long", f"整篇有 {len(whole)} 个字，超过 {thoughts.max_chars()} 个字的回答不能全文选录，摘一段吧")
                e = {"answer": answer, "full": True, "added_at": now()}
            else:
                found = thoughts.locate(row["body"], text)
                if found is None:
                    raise ApiError(400, "not_in_original", f"这一段在原文里找不到：{thoughts.diverge(row['body'], text)}。"
                                   "摘录要是原文里连续的一段、一字不差（空格和换行不算）")
                if len(found) > thoughts.max_chars():
                    raise ApiError(400, "too_long", f"这一段有 {len(found)} 个字，一条最多 {thoughts.max_chars()} 个字")
                # 粘贴来的跟存着的只差空白，还是原来那一条。
                e = old.get((answer, found)) or {"answer": answer, "text": found, "added_at": now()}
        if _thought_key(e) in seen:
            raise ApiError(400, "duplicate", "这篇已经全文选录了" if e.get("full") else "这一段已经摘过了")
        seen.add(_thought_key(e))
        out.append({"answer": e["answer"], "full": True, "added_at": e["added_at"]} if e.get("full")
                   else {"answer": e["answer"], "text": e["text"], "added_at": e["added_at"]})
    store.kv_set(sconn, thoughts.KEY, json.dumps(out, ensure_ascii=False))
    return {"items": _thought_items(conn, sconn)}


def admin_zhihu_answers(conn, sconn, q: dict) -> dict:
    """后台挑回答用：知乎上还在的回答，q 按标题和正文找（不分大小写）。order 是 hot（按热度，即「最火」分数，高到低；
    热度是 0 的不列，所有者定的）、newest（按发布日期，新到旧）或 random（随机拣选：seed 相同拣出来的就相同，
    后台带着它回到来时的那一批；不给 seed 每次都不一样）。offset 翻页。
    每条另带 picked：这个站点已经从它摘了几段（不算全文选录），picked_full：是不是全文选录了。"""
    limit = _int_param(q, "limit", "50", 1, 100)
    offset = _int_param(q, "offset", "0", 0, 100000)
    order = _one(q, "order", "hot")
    if order not in ADMIN_ANSWERS_ORDERS:
        raise ApiError(400, "bad_order", f"order 只能是 {', '.join(ADMIN_ANSWERS_ORDERS)}")
    seed = _one(q, "seed", "")
    if seed and not RANDOM_SEED.match(seed):
        raise ApiError(400, "bad_seed", "seed 是 1–12 位数字")
    score = hot_score()
    where, params = ["content_type = 'answer'", "last_seen_at >= %s"], [_gone_before(conn)]
    if order == "hot":
        where.append(f"{score} > 0")
    kw = _one(q, "q", "").strip()
    if kw:
        like = "%" + kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(title ILIKE %s OR body ILIKE %s)")
        params += [like, like]
    cond = " AND ".join(where)
    total = conn.execute(f"SELECT COUNT(*) AS n FROM zhihu_contents WHERE {cond}", params).fetchone()["n"]
    order_params: list = []
    if order == "hot":
        by = f"{score} DESC, id DESC"
    elif order == "newest":
        by = "created_at DESC, id DESC"
    elif seed:
        by, order_params = "md5(id || ':' || %s), id", [seed]
    else:
        by = "random()"
    rows = conn.execute(
        f"SELECT {LIST_COLS}, {score} AS hot_score FROM zhihu_contents WHERE {cond} ORDER BY {by} LIMIT %s OFFSET %s",
        params + order_params + [limit, offset]).fetchall()
    picked: dict[str, int] = {}
    full = set()
    for e in _saved_thoughts(sconn):
        if e.get("full"):
            full.add(e["answer"])
        else:
            picked[e["answer"]] = picked.get(e["answer"], 0) + 1
    gone_before = _gone_before(conn)
    return {
        "items": [dict(_item(r, gone_before), hot_score=_num(r["hot_score"]), picked=picked.get(r["id"].split(":", 1)[1], 0),
                       picked_full=r["id"].split(":", 1)[1] in full)
                  for r in rows],
        "total": total,
        "next_offset": offset + limit if offset + limit < total else None,
        # 热度怎么算的，后台照着写给人看。
        "hot_weights": cfg("zhihu", "hot_weights"),
    }


def admin_zhihu_answer(conn, sconn, token: str) -> dict:
    """后台摘录页：一篇回答（删了的也给，gone 是 true），paragraphs 是原文的纯文本、一段一个（还没取到全文是 null），
    excerpts 是这个站点已经从它摘的几段，full_picked 是这个站点是不是已经全文选录了它；full_chars 是整篇几个字，
    full_allowed 是能不能全文选录（有文字、不超过 thoughts.max_chars()）。"""
    if not ANSWER_TOKEN.match(token):
        raise ApiError(404, "not_found")
    row = conn.execute(f"SELECT {LIST_COLS}, body FROM zhihu_contents WHERE id = %s", (f"answer:{token}",)).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    out = _item(row, _gone_before(conn))
    out["paragraphs"] = thoughts.paragraphs(row["body"]) if row["body"] is not None else None
    whole = thoughts.full_text(row["body"]) if row["body"] is not None else ""
    out["full_chars"] = len(whole)
    out["full_allowed"] = 0 < len(whole) <= thoughts.max_chars()
    saved = [e for e in _saved_thoughts(sconn) if e["answer"] == token]
    out["excerpts"] = [e["text"] for e in saved if not e.get("full")]
    out["full_picked"] = any(e.get("full") for e in saved)
    return out


def _strs(v) -> list[str]:
    """豆瓣的详细信息字段大多是字符串列表，偶尔是单个字符串或缺省；一律换成去掉空串的字符串列表。"""
    if isinstance(v, str):
        v = [v]
    return [x.strip() for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []


def featured_ids(sconn) -> list[str]:
    """代表作品：这个站点的后台保存过的（站点库 kv 里的 douban:featured）为准；还没保存过，用 config.json 的 douban.featured。"""
    saved = store.kv_get(sconn, "douban:featured")
    return json.loads(saved) if saved is not None else _strs(cfg("douban", "featured"))


SHOWCASE_KEY = "douban:showcase"
MAX_INTRO = 2000
MAX_LINK = 500
LINK_RE = re.compile(r"^https?://[^\s<>\"']+$")


def showcase(sconn) -> dict[str, dict]:
    """代表作品的展示信息（所有者在后台填的，存在这个站点的库）：条目号 → {intro 作品说明, photo 配图（豆瓣人物图库里的图片号）, link 作品专站链接}，都可以空。"""
    saved = store.kv_get(sconn, SHOWCASE_KEY)
    return json.loads(saved) if saved else {}


def _photo_ids(conn) -> set[str]:
    since = int(store.kv_get(conn, "douban:photos_last_full_list_at", "0"))
    return {r["id"] for r in conn.execute(
        "SELECT id FROM douban_photos WHERE last_seen_at >= %s AND image IS NOT NULL", (since,)).fetchall()}


def set_featured(conn, sconn, body: dict) -> dict:
    """后台保存代表作品：body 是 {"ids": [条目号, …], "showcase": {条目号: {"intro": 作品说明, "photo": 图库图片号, "link": 专站链接}}}。
    ids 只认人物页上现有的作品（数据源库里的），空列表就是不要代表作品。showcase 可以不给（不给就不动已存的）；给了就整个换掉：
    键要是人物页上现有的作品，intro 最多 2000 字，photo 要是人物图库里现有的图（空串是不配图），link 要是 http(s) 地址（空串是没有专站），
    三样都空的不存。存进这个站点的库。"""
    ids = body.get("ids")
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids) or len(ids) > 100:
        raise ApiError(400, "bad_ids", "ids 要是条目号字符串的列表")
    since = int(store.kv_get(conn, "douban:last_full_list_at", "0"))
    shown = {r["id"] for r in conn.execute("SELECT id FROM douban_works WHERE last_seen_at >= %s", (since,)).fetchall()}
    unknown = [x for x in ids if x not in shown]
    if unknown:
        raise ApiError(400, "unknown_work", f"人物页上没有这些作品：{', '.join(unknown[:5])}")
    clean = None
    if "showcase" in body:
        raw = body["showcase"]
        if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in raw.items()):
            raise ApiError(400, "bad_showcase", "showcase 要是 {条目号: {intro, photo, link}}")
        bad = [k for k in raw if k not in shown]
        if bad:
            raise ApiError(400, "unknown_work", f"人物页上没有这些作品：{', '.join(bad[:5])}")
        photos = _photo_ids(conn)
        clean = {}
        for k, v in raw.items():
            if not all(isinstance(v.get(f, ""), str) for f in ("intro", "photo", "link")):
                raise ApiError(400, "bad_showcase", f"作品 {k} 的 intro、photo、link 要是字符串")
            intro = v.get("intro", "").replace("\r\n", "\n").strip()
            photo, link = v.get("photo", "").strip(), v.get("link", "").strip()
            if len(intro) > MAX_INTRO:
                raise ApiError(400, "intro_too_long", f"作品 {k} 的作品说明超过 {MAX_INTRO} 字")
            if photo and photo not in photos:
                raise ApiError(400, "unknown_photo", f"人物图库里没有这张图：{photo}")
            if link and (len(link) > MAX_LINK or not LINK_RE.match(link)):
                raise ApiError(400, "bad_link", f"作品 {k} 的专站链接要是 http 或 https 开头的地址（最多 {MAX_LINK} 个字符）")
            if intro or photo or link:
                clean[k] = {"intro": intro, "photo": photo, "link": link}
    ids = list(dict.fromkeys(ids))
    store.kv_set(sconn, "douban:featured", json.dumps(ids))
    if clean is not None:
        store.kv_set(sconn, SHOWCASE_KEY, json.dumps(clean, ensure_ascii=False))
    return {"featured": ids, **({"showcase": clean} if clean is not None else {})}


def douban_photos(conn) -> dict:
    """所有者豆瓣人物图库里的图（下载下来了的，按图库里的顺序）：id、caption（所有者给这张图填的完整标题，还没取到就是列表页上被截断的说明）、width/height（l 档的像素尺寸）、
    original_width/original_height（原图尺寸）。图本身 /v1/douban/photos/{id}，缩略图 /v1/douban/photos/{id}/thumb。"""
    since = int(store.kv_get(conn, "douban:photos_last_full_list_at", "0"))
    rows = conn.execute(
        "SELECT id, caption, title, width, height, image_width, image_height FROM douban_photos"
        " WHERE last_seen_at >= %s AND image IS NOT NULL ORDER BY position", (since,)).fetchall()
    return {"items": [{"id": r["id"], "caption": r["caption"] if r["title"] is None else r["title"], "width": r["image_width"], "height": r["image_height"],
                       "original_width": r["width"], "original_height": r["height"]} for r in rows]}


def piwigo_index(conn) -> dict[str, dict]:
    """公开照片的号 → {"updated_at", "paths": 各档缩略图在 Piwigo 里的路径}。"""
    since = _flickr_since(conn, "piwigo")
    rows = conn.execute("SELECT id, updated_at, raw->'paths' AS paths FROM piwigo_photos WHERE last_seen_at >= %s", (since,)).fetchall()
    return {r["id"]: {"updated_at": iso(r["updated_at"]), "paths": r["paths"]} for r in rows}


# 取图用的那份放内存里一分钟：相册页一次要几百张小图，每张都连一次库会把托管库的连接数占满。
PIWIGO_INDEX_SECONDS = 60
_piwigo_index_lock = threading.Lock()
_piwigo_index: tuple[float, dict] | None = None


def _piwigo_index_cached() -> dict[str, dict]:
    global _piwigo_index
    with _piwigo_index_lock:
        if not _piwigo_index or time.monotonic() - _piwigo_index[0] >= PIWIGO_INDEX_SECONDS:
            with store.connect() as conn:
                _piwigo_index = (time.monotonic(), piwigo_index(conn))
        return _piwigo_index[1]


def piwigo_image(index: dict, photo_id: str, q: dict, have: str | None = None) -> tuple[bytes | None, str, str]:
    """Piwigo 里一张公开照片的一档缩略图（size 是尺寸简写），现取；返回内容、类型、ETag。
    have 是对方手里那份的 ETag，没变就不取、内容给 None。不在公开照片里、没有这一档的 404。"""
    size = _one(q, "size", "l")
    if size not in piwigo.SIZES:
        raise ApiError(400, "bad_size", f"size 只能是 {', '.join(piwigo.SIZES)}")
    photo = index.get(photo_id)
    path = photo and photo["paths"].get(piwigo.SIZES[size])
    if not path:
        raise ApiError(404, "not_found")
    etag = f'"{photo_id}-{piwigo.SIZES[size]}-{photo["updated_at"]}"'
    if have == etag:
        return None, "", etag
    try:
        return (*piwigo.image(path), etag)
    except piwigo.FetchError as e:
        log(f"api: piwigo 取图失败：{e}")
        raise ApiError(502, "upstream") from None


def piwigo_video_path(conn, photo_id: str) -> str:
    """一个公开视频网页版在 Piwigo 里的路径；不是视频、不公开、还没有网页版的 404。"""
    since = _flickr_since(conn, "piwigo")
    row = conn.execute("SELECT raw FROM piwigo_photos WHERE id = %s AND last_seen_at >= %s", (photo_id, since)).fetchone()
    path = row and row["raw"]["paths"].get("video")
    if not path:
        raise ApiError(404, "not_found")
    return path


def douban_photo_image(conn, photo_id: str, thumb: bool) -> bytes:
    """一张图库图（l 档，thumb 是 m 档）的 JPEG。已经不在图库里的 404。"""
    since = int(store.kv_get(conn, "douban:photos_last_full_list_at", "0"))
    row = conn.execute(f"SELECT {'thumb' if thumb else 'image'} AS data FROM douban_photos WHERE id = %s AND last_seen_at >= %s",
                       (photo_id, since)).fetchone()
    if not row or row["data"] is None:
        raise ApiError(404, "not_found")
    return bytes(row["data"])


def _showcase_item(v: dict, photos: dict) -> dict:
    p = photos.get(v.get("photo") or "")
    return {"intro": v.get("intro", ""), "link": v.get("link", ""),
            "photo": {"id": p["id"], "width": p["image_width"], "height": p["image_height"],
                      "caption": p["caption"] if p["title"] is None else p["title"]} if p else None}


def douban_works(conn, featured: list[str], info: dict | None = None) -> dict:
    """所有者豆瓣人物页上的图书作品，按人物页的顺序（出版时间新到旧）。cover 是封面的文件名，还没下载到是 null，
    cover_width、cover_height 是它的像素尺寸。featured 标出代表作品（可以几部，见 featured_ids）。
    showcase 是所有者填的展示信息（见 showcase）：intro 作品说明、photo 配图（{id, width, height, caption 题注——所有者在豆瓣图库里给这张图填的标题}，图库里没了或没配是 null）、link 作品专站链接，没填的是空串。
    详细信息还没取到时，那几个字段是空串、空列表。"""
    since = int(store.kv_get(conn, "douban:last_full_list_at", "0"))
    featured = set(featured)
    info = info or {}
    photo_ids = {v.get("photo") for v in info.values() if v.get("photo")}
    photos = {r["id"]: r for r in conn.execute(
        "SELECT id, caption, title, image_width, image_height FROM douban_photos WHERE id = ANY(%s) AND last_seen_at >= %s AND image IS NOT NULL",
        (list(photo_ids), int(store.kv_get(conn, "douban:photos_last_full_list_at", "0")))).fetchall()} if photo_ids else {}
    rows = conn.execute(
        "SELECT id, title, year, url, cover_file, cover_fetched, cover_width, cover_height, detail FROM douban_works"
        " WHERE last_seen_at >= %s ORDER BY position",
        (since,),
    ).fetchall()
    items = []
    for r in rows:
        has = bool(r["cover_file"]) and r["cover_fetched"] == r["cover_file"]
        d = r["detail"] or {}
        items.append({
            "id": r["id"],
            "title": r["title"],
            "year": r["year"],
            "url": r["url"],
            "cover": r["cover_file"] if has else None,
            "cover_width": r["cover_width"] if has else None,
            "cover_height": r["cover_height"] if has else None,
            "featured": r["id"] in featured,
            "showcase": _showcase_item(info.get(r["id"]) or {}, photos),
            "subtitle": " ".join(_strs(d.get("subtitle"))),
            "authors": _strs(d.get("author")),
            "translators": _strs(d.get("translator")),
            "press": " / ".join(_strs(d.get("press"))),
            "pubdate": next(iter(_strs(d.get("pubdate"))), ""),
            "pages": next(iter(_strs(d.get("pages"))), ""),
            "intro": d.get("intro") if isinstance(d.get("intro"), str) else "",
        })
    return {"items": items}


REVIEW_COLS = ("id, kind, url, title, summary, created_at, rating, useful_count, comment_count, subject_id, subject_title, "
               "content IS NOT NULL AS has_content")


def _review(row: dict) -> dict:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "url": row["url"],
        "title": row["title"],
        "summary": row["summary"],
        "created_at": iso(row["created_at"]),
        "rating": row["rating"],
        "useful_count": row["useful_count"],
        "comment_count": row["comment_count"],
        "subject_id": row["subject_id"],
        "subject_title": row["subject_title"],
        "has_content": row["has_content"],
    }


def _reviews_since(conn) -> int:
    return int(store.kv_get(conn, "douban_reviews:last_full_list_at", "0"))


def douban_review(conn, review_id: str) -> dict:
    """一篇评论，带全文（豆瓣的 HTML，还没取到是 null）。已删、不公开的也给，gone 是 true。"""
    row = conn.execute(f"SELECT {REVIEW_COLS}, content, last_seen_at FROM douban_reviews WHERE id = %s",
                       (review_id,)).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    return dict(_review(row), content=row["content"], gone=row["last_seen_at"] < _reviews_since(conn))


FLICKR_COLS = "id, title, description, media, date_taken, uploaded_at, updated_at, tags, sizes, last_seen_at"
MEDIA = ("photo", "video")


# 照片和相册的查询 Flickr、Piwigo 共用：src 是表名和 kv 键的前缀（piwigo 的两张表跟 flickr 的同样结构，见 piwigo.py）。
def _flickr_since(conn, src: str = "flickr") -> int:
    return int(store.kv_get(conn, f"{src}:last_full_list_at", "0"))


def _flickr_item(row: dict, since: int, src: str = "flickr") -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "description": row["description"],
        "media": row["media"],
        # Flickr 的是相机本地时间的文本（不带时区）；Piwigo 的是 UTC 时刻（带 Z）。
        "date_taken": row["date_taken"],
        "uploaded_at": iso(row["uploaded_at"]),
        "updated_at": iso(row["updated_at"]),
        "tags": row["tags"],
        "sizes": row["sizes"],
        # 按照片号找页面的地址，不用知道用户号（接口进程手里没有），Flickr 会跳到照片页。
        "url": f"https://www.flickr.com/photo.gne?id={row['id']}" if src == "flickr" else "",
        "gone": row["last_seen_at"] < since,
    }


def _media(q: dict) -> list[str]:
    media = [m for v in q.get("media", []) for m in v.split(",") if m]
    if any(m not in MEDIA for m in media):
        raise ApiError(400, "bad_media", f"media 只能是 {', '.join(MEDIA)}")
    return media


def flickr_random(conn, q: dict, src: str = "flickr") -> dict:
    """所有者相册里随机抽 n 条（不含已经不在照片流里的）。media=photo 或 video 只要一种，不给就都要。"""
    n = _int_param(q, "n", "20", 1, MAX_RANDOM)
    media = _media(q)
    since = _flickr_since(conn, src)
    where, params = ["last_seen_at >= %s"], [since]
    if media:
        where.append("media = ANY(%s)")
        params.append(media)
    rows = conn.execute(f"SELECT {FLICKR_COLS} FROM {src}_photos WHERE {' AND '.join(where)} ORDER BY random() LIMIT %s",
                        params + [n]).fetchall()
    return {"items": [_flickr_item(r, since, src) for r in rows]}


def flickr_photos(conn, q: dict) -> dict:
    """所有者相册里的照片和视频，按拍摄时间新到旧，游标翻页（和 /v1/zhihu/contents 一样的 cursor）。"""
    limit = _int_param(q, "limit", "50", 1, MAX_LIMIT)
    media = _media(q)
    since = _flickr_since(conn)
    where, params = [], []
    if media:
        where.append("media = ANY(%s)")
        params.append(media)
    if _one(q, "include_gone", "0") != "1":
        where.append("last_seen_at >= %s")
        params.append(since)
    total = conn.execute("SELECT COUNT(*) AS n FROM flickr_photos" + (" WHERE " + " AND ".join(where) if where else ""),
                         params).fetchone()["n"]
    cursor = _one(q, "cursor", "")
    if cursor:
        value, row_id = _decode_cursor(cursor, "taken")
        where.append("(date_taken, id) < (%s, %s)")
        params += [value, row_id]
    rows = conn.execute(
        f"SELECT {FLICKR_COLS} FROM flickr_photos" + (" WHERE " + " AND ".join(where) if where else "")
        + " ORDER BY date_taken DESC, id DESC LIMIT %s", params + [limit + 1]).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [_flickr_item(r, since) for r in rows],
        "next_cursor": _encode_cursor("taken", rows[-1]["date_taken"], rows[-1]["id"]) if more else None,
        "total": total,
    }


ALBUM_COLS = ("id, owner, title, description, position, primary_photo, photo_count, video_count, created_at, updated_at, "
              "photos, last_seen_at")


def _albums_since(conn, src: str = "flickr") -> int:
    return int(store.kv_get(conn, f"{src}:albums_last_full_list_at", "0"))


def _covers(conn, rows: list[dict], src: str = "flickr") -> dict[str, dict]:
    """相册的封面就是它的主照片：到照片表里取那几张的尺寸。主照片不公开（照片表里没有）就没有封面。"""
    ids = [r["primary_photo"] for r in rows if r["primary_photo"]]
    if not ids:
        return {}
    return {r["id"]: r["sizes"] for r in conn.execute(f"SELECT id, sizes FROM {src}_photos WHERE id = ANY(%s)", (ids,)).fetchall()}


def _album_item(row: dict, covers: dict, since: int, src: str = "flickr") -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "description": row["description"],
        "photo_count": row["photo_count"],
        "video_count": row["video_count"],
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
        "primary": row["primary_photo"] or None,
        # 主照片各尺寸的地址和像素尺寸，跟照片条目的 sizes 一样；拿不到是 null。
        "cover": covers.get(row["primary_photo"]),
        "url": f"https://www.flickr.com/photos/{row['owner']}/albums/{row['id']}" if src == "flickr" else "",
        "gone": row["last_seen_at"] < since,
    }


def flickr_albums(conn, q: dict, src: str = "flickr") -> dict:
    """所有者的相册，按 Flickr 上的顺序。include_gone=1 连已经删了、不公开了的也给。"""
    since = _albums_since(conn, src)
    where = "" if _one(q, "include_gone", "0") == "1" else " WHERE last_seen_at >= %s"
    rows = conn.execute(f"SELECT {ALBUM_COLS} FROM {src}_albums{where} ORDER BY position, id",
                        () if not where else (since,)).fetchall()
    covers = _covers(conn, rows, src)
    return {"items": [_album_item(r, covers, since, src) for r in rows]}


def _collections(conn) -> dict[str, dict]:
    """Piwigo 的合集（piwigo.py 的 collection_list 存的整棵树），号 → 节点，按树形顺序。"""
    return {c["id"]: c for c in json.loads(store.kv_get(conn, "piwigo:collections", "[]"))}


def _collection_chain(nodes: dict, cid: str) -> list[str]:
    """这个合集和它上面各级，从近到远。"""
    out: list[str] = []
    while cid in nodes and cid not in out:
        out.append(cid)
        cid = nodes[cid]["parent"] or ""
    return out


def _collection_items(conn, nodes: dict, ids: list[str]) -> list[dict]:
    """合集的摘要：下面所有层的相册有几本、最晚的更新时间；封面用排在最前面那本有封面的相册的。"""
    def under(cid: str) -> list[str]:
        mine = nodes[cid]["albums"] + nodes[cid]["also"]
        return mine + [a for c in nodes.values() if c["parent"] == cid for a in under(c["id"])]

    inside = {cid: list(dict.fromkeys(under(cid))) for cid in ids}
    rows = {r["id"]: r for r in conn.execute(
        "SELECT id, primary_photo, updated_at FROM piwigo_albums WHERE id = ANY(%s) AND last_seen_at >= %s",
        (sorted({a for v in inside.values() for a in v}), _albums_since(conn, "piwigo"))).fetchall()}
    covers = _covers(conn, list(rows.values()), "piwigo")
    out = []
    for cid in ids:
        mine = [rows[a] for a in inside[cid] if a in rows]
        first = next((r for r in mine if r["primary_photo"] in covers), None)
        out.append({
            "id": cid, "title": nodes[cid]["title"],
            "updated_at": iso(max((r["updated_at"] for r in mine), default=0)),
            "album_count": len(mine), "collection_count": sum(c["parent"] == cid for c in nodes.values()),
            "primary": first["primary_photo"] if first else None,
            "cover": covers[first["primary_photo"]] if first else None,
        })
    return out


def piwigo_collection(conn, cid: str) -> dict:
    """一个合集：parents 是它上面各级合集（从近到远），collections 是下一级合集，albums 是直接放在里面的相册。没有的回 404。"""
    nodes = _collections(conn)
    node = nodes.get(cid)
    if not node:
        raise ApiError(404, "not_found")
    out = _collection_items(conn, nodes, [cid])[0]
    out["description"] = node["description"]
    out["parents"] = _collection_items(conn, nodes, _collection_chain(nodes, cid)[1:])
    out["collections"] = _collection_items(conn, nodes, [c["id"] for c in nodes.values() if c["parent"] == cid])
    ids = list(dict.fromkeys(node["albums"] + node["also"]))
    since = _albums_since(conn, "piwigo")
    rows = {r["id"]: r for r in conn.execute(f"SELECT {ALBUM_COLS} FROM piwigo_albums WHERE id = ANY(%s) AND last_seen_at >= %s",
                                             (ids, since)).fetchall()}
    covers = _covers(conn, list(rows.values()), "piwigo")
    out["albums"] = [_album_item(rows[i], covers, since, "piwigo") for i in ids if i in rows]
    return out


def _album_collections(conn, album_id: str) -> list[dict]:
    """直接装着这本相册的合集：先是它自己的上层，再是另外算它在内的。"""
    nodes = _collections(conn)
    ids = list(dict.fromkeys(c for key in ("albums", "also") for c, n in nodes.items() if album_id in n[key]))
    return _collection_items(conn, nodes, ids) if ids else []


def flickr_album(conn, album_id: str, q: dict, src: str = "flickr") -> dict:
    """一本相册，带它的照片（按相册里的顺序，offset / limit 翻页）。成员还没取到时 photos 是空的、total 是 null；
    相册里不公开的照片照片表里没有，跳过，所以一页可能少于 limit 条。已删、不公开的相册也给，gone 是 true。"""
    limit = _int_param(q, "limit", "100", 1, MAX_LIMIT)
    offset = _int_param(q, "offset", "0", 0, 1_000_000)
    row = conn.execute(f"SELECT {ALBUM_COLS} FROM {src}_albums WHERE id = %s", (album_id,)).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    out = _album_item(row, _covers(conn, [row], src), _albums_since(conn, src), src)
    ids = row["photos"]
    page = (ids or [])[offset:offset + limit]
    since = _flickr_since(conn, src)
    found = {r["id"]: r for r in conn.execute(f"SELECT {FLICKR_COLS} FROM {src}_photos WHERE id = ANY(%s)", (page,)).fetchall()}
    out["photos"] = [_flickr_item(found[i], since, src) for i in page if i in found]
    out["total"] = None if ids is None else len(ids)
    out["next_offset"] = offset + limit if ids is not None and offset + limit < len(ids) else None
    if src == "piwigo":
        out["collections"] = _album_collections(conn, album_id)
    return out


def flickr_photo(conn, photo_id: str, src: str = "flickr") -> dict:
    """一张照片或视频，另加 albums：包含它的相册（摘要，跟 /v1/flickr/albums 的条目一样，按 Flickr 上相册的顺序，不含已删的），
    exif：拍摄参数（{"camera", "tags": {EXIF 字段名: Flickr 给的原样文本}}，还没取到是 null，取过但不公开的两样都空），
    location：地点（经纬度、精度、各级地点名，没有地点或还没取到是 null）。已经不在照片流里的也给，gone 是 true；没有的回 404。"""
    row = conn.execute(f"SELECT {FLICKR_COLS}, exif, location, raw FROM {src}_photos WHERE id = %s", (photo_id,)).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    out = _flickr_item(row, _flickr_since(conn, src), src)
    out["exif"] = row["exif"]
    out["location"] = row["location"]
    # 评论只有 Piwigo 的照片有，按时间从早到晚。
    out["comments"] = [{"date": iso(c["at"]), "author": c["author"], "content": c["content"]} for c in row["raw"].get("comments", [])] \
        if src == "piwigo" else []
    out["license"] = row["raw"].get("license") if src == "piwigo" else None
    since = _albums_since(conn, src)
    arows = conn.execute(f"SELECT {ALBUM_COLS} FROM {src}_albums WHERE photos ? %s AND last_seen_at >= %s ORDER BY position, id",
                         (photo_id, since)).fetchall()
    covers = _covers(conn, arows, src)
    out["albums"] = [_album_item(r, covers, since, src) for r in arows]
    return out


def flickr_stream(conn, photo_id: str, q: dict, src: str = "flickr") -> dict:
    """照片流里这一张和它前后各 n 张（不够 n 张就有多少给多少）。照片流的顺序是 Flickr 的发布时间（dateupload），这里从早到晚排；
    start 是 items 第一条在整个照片流里排第几（最早的是 1），total 是照片流一共几张。不含已经不在照片流里的，
    这一张本身不在照片流里（删了、不公开）或没有回 404。"""
    n = _int_param(q, "n", "50", 1, MAX_LIMIT)
    since = _flickr_since(conn, src)
    row = conn.execute(f"SELECT uploaded_at FROM {src}_photos WHERE id = %s AND last_seen_at >= %s", (photo_id, since)).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    # 同一秒发布的按照片号排，只是为了顺序固定。
    key = (row["uploaded_at"], photo_id)
    earlier = conn.execute(f"SELECT {FLICKR_COLS} FROM {src}_photos WHERE last_seen_at >= %s AND (uploaded_at, id) < (%s, %s)"
                           " ORDER BY uploaded_at DESC, id DESC LIMIT %s", (since, *key, n)).fetchall()
    rest = conn.execute(f"SELECT {FLICKR_COLS} FROM {src}_photos WHERE last_seen_at >= %s AND (uploaded_at, id) >= (%s, %s)"
                        " ORDER BY uploaded_at, id LIMIT %s", (since, *key, n + 1)).fetchall()
    counts = conn.execute("SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE (uploaded_at, id) < (%s, %s)) AS before"
                          f" FROM {src}_photos WHERE last_seen_at >= %s", (*key, since)).fetchone()
    return {
        "items": [_flickr_item(r, since, src) for r in [*reversed(earlier), *rest]],
        "start": counts["before"] - len(earlier) + 1,
        "total": counts["total"],
    }


BILI_COLS = "bvid, aid, cid, title, description, cover, duration, published_at, view_count, last_seen_at"
# updated_at：里面最新那个视频的发布时间（合集、系列本身没有可靠的更新时间），卡片上的日期用它。
BILI_COLLECTION_COLS = ("id, kind, name, description, cover, position, videos, last_seen_at,"
                        " (SELECT max(v.published_at) FROM bilibili_videos v WHERE v.bvid IN"
                        " (SELECT jsonb_array_elements_text(bilibili_collections.videos))) AS updated_at")


def _bili_since(conn) -> int:
    return int(store.kv_get(conn, "bilibili:last_full_list_at", "0"))


def _bili_collections_since(conn) -> int:
    return int(store.kv_get(conn, "bilibili:collections_last_full_list_at", "0"))


def _bili_item(row: dict, since: int) -> dict:
    return {
        "bvid": row["bvid"],
        "aid": row["aid"],
        # 第一 P 的 cid，嵌入播放器要带（bilibili_cid 任务取）；还没取到是 null。
        "cid": row["cid"],
        "title": row["title"],
        "description": row["description"],
        # i0.hdslb.com 上的封面，B站图床认 Referer，前端经本站的图片代理取。
        "cover": row["cover"],
        # 秒。
        "duration": row["duration"],
        "published_at": iso(row["published_at"]),
        "view_count": row["view_count"],
        "url": f"https://www.bilibili.com/video/{row['bvid']}",
        "gone": row["last_seen_at"] < since,
    }


def _bili_collection_item(row: dict, since: int) -> dict:
    sid, kind = row["id"][2:], row["kind"]
    mid = str(cfg("bilibili", "mid") or "")
    return {
        # 合集是 ss<合集号>，系列是 sr<系列号>。
        "id": row["id"],
        "kind": kind,
        "name": row["name"],
        "description": row["description"],
        "cover": row["cover"],
        "count": len(row["videos"] or []),
        "updated_at": iso(row["updated_at"]) if row["updated_at"] else None,
        "url": f"https://space.bilibili.com/{mid}/lists/{sid}?type={kind}",
        "gone": row["last_seen_at"] < since,
    }


def bilibili_random(conn, q: dict) -> dict:
    """所有者的 B站投稿里随机抽 n 个（不含已经删了或不公开的）。"""
    n = _int_param(q, "n", "20", 1, MAX_RANDOM)
    since = _bili_since(conn)
    rows = conn.execute(f"SELECT {BILI_COLS} FROM bilibili_videos WHERE last_seen_at >= %s ORDER BY random() LIMIT %s",
                        (since, n)).fetchall()
    return {"items": [_bili_item(r, since) for r in rows]}


def bilibili_video(conn, bvid: str) -> dict:
    """一个视频，另加 collections：包含它的合集和系列（按所有者空间里的顺序，不含已删的）。没有的回 404。"""
    row = conn.execute(f"SELECT {BILI_COLS} FROM bilibili_videos WHERE bvid = %s", (bvid,)).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    out = _bili_item(row, _bili_since(conn))
    since = _bili_collections_since(conn)
    crows = conn.execute(f"SELECT {BILI_COLLECTION_COLS} FROM bilibili_collections WHERE videos ? %s AND last_seen_at >= %s"
                         " ORDER BY position, id", (bvid, since)).fetchall()
    out["collections"] = [_bili_collection_item(r, since) for r in crows]
    return out


def bilibili_collections(conn) -> dict:
    """所有者的合集和系列，按他空间里的顺序（不含已删的）。"""
    since = _bili_collections_since(conn)
    rows = conn.execute(f"SELECT {BILI_COLLECTION_COLS} FROM bilibili_collections WHERE last_seen_at >= %s ORDER BY position, id",
                        (since,)).fetchall()
    return {"items": [_bili_collection_item(r, since) for r in rows]}


def bilibili_collection(conn, cid: str) -> dict:
    """一个合集或系列，带里面的视频（按里面的顺序；视频表里没有的跳过）。已删的也给，gone 是 true；没有的回 404。"""
    row = conn.execute(f"SELECT {BILI_COLLECTION_COLS} FROM bilibili_collections WHERE id = %s", (cid,)).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    out = _bili_collection_item(row, _bili_collections_since(conn))
    ids = row["videos"] or []
    since = _bili_since(conn)
    found = {r["bvid"]: r for r in conn.execute(f"SELECT {BILI_COLS} FROM bilibili_videos WHERE bvid = ANY(%s)", (ids,)).fetchall()}
    out["videos"] = [_bili_item(found[b], since) for b in ids if b in found]
    return out


YT_COLS = "id, title, description, thumbnail, thumbnail_width, thumbnail_height, duration, published_at, last_seen_at"
BVID = re.compile(r"^BV[0-9A-Za-z]{10}$")
YTID = re.compile(r"^[0-9A-Za-z_-]{11}$")


def _yt_since(conn) -> int:
    return int(store.kv_get(conn, "youtube:last_full_list_at", "0"))


def _yt_item(row: dict, since: int) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "description": row["description"],
        # i.ytimg.com 上最大那一档缩略图和它的像素尺寸，前端经本站的图片代理取。
        "thumbnail": row["thumbnail"],
        "thumbnail_width": row["thumbnail_width"],
        "thumbnail_height": row["thumbnail_height"],
        "duration": row["duration"],
        "published_at": iso(row["published_at"]),
        "url": f"https://www.youtube.com/watch?v={row['id']}",
        "gone": row["last_seen_at"] < since,
    }


def video_pairs(sconn) -> list[dict]:
    """B站和 YouTube 上同一个素材的对照表（所有者在这个站点的后台手工配的，站点库 kv 里的 video:pairs）：
    [{"bilibili": 视频号, "youtube": 视频号}, …]。"""
    saved = store.kv_get(sconn, "video:pairs")
    return json.loads(saved) if saved is not None else []


def set_video_pairs(conn, sconn, body: dict) -> dict:
    """后台保存对照表：body 是 {"pairs": [{"bilibili": …, "youtube": …}, …]}。两边都要是现有的视频（数据源库里还在的），
    一个视频只能配一次。存进这个站点的库。"""
    pairs = body.get("pairs")
    if not isinstance(pairs, list) or len(pairs) > 2000:
        raise ApiError(400, "bad_pairs", "pairs 要是对照的列表")
    bili = {r["bvid"] for r in conn.execute("SELECT bvid FROM bilibili_videos WHERE last_seen_at >= %s", (_bili_since(conn),)).fetchall()}
    yt = {r["id"] for r in conn.execute("SELECT id FROM youtube_videos WHERE last_seen_at >= %s", (_yt_since(conn),)).fetchall()}
    out, seen_b, seen_y = [], set(), set()
    for p in pairs:
        b, y = (p.get("bilibili"), p.get("youtube")) if isinstance(p, dict) else (None, None)
        if not (isinstance(b, str) and BVID.match(b) and isinstance(y, str) and YTID.match(y)):
            raise ApiError(400, "bad_pairs", "每一对要有 bilibili（BV 开头的视频号）和 youtube（11 位视频号）")
        if b not in bili or y not in yt:
            raise ApiError(400, "unknown_video", f"没有这个视频：{b if b not in bili else y}")
        if b in seen_b or y in seen_y:
            raise ApiError(400, "duplicate", f"一个视频只能配一次：{b if b in seen_b else y}")
        seen_b.add(b)
        seen_y.add(y)
        out.append({"bilibili": b, "youtube": y})
    store.kv_set(sconn, "video:pairs", json.dumps(out))
    return {"pairs": out}


def admin_video_pairs(conn, sconn) -> dict:
    """后台的对照表页：现有的对照，和两边现有的全部视频（新到旧，配对时挑）。"""
    bs, ys = _bili_since(conn), _yt_since(conn)
    bili = conn.execute(f"SELECT {BILI_COLS} FROM bilibili_videos WHERE last_seen_at >= %s ORDER BY published_at DESC, bvid", (bs,)).fetchall()
    yt = conn.execute(f"SELECT {YT_COLS} FROM youtube_videos WHERE last_seen_at >= %s ORDER BY published_at DESC, id", (ys,)).fetchall()
    return {"pairs": video_pairs(sconn), "bilibili": [_bili_item(r, bs) for r in bili], "youtube": [_yt_item(r, ys) for r in yt]}


def _works(conn, sconn) -> list[dict]:
    """全部「视频作品」：B站的每个视频一条（配了对的带上 YouTube 那一份），再加只在 YouTube 上的。不含已删的。"""
    bs, ys = _bili_since(conn), _yt_since(conn)
    bili = {r["bvid"]: _bili_item(r, bs) for r in conn.execute(
        f"SELECT {BILI_COLS} FROM bilibili_videos WHERE last_seen_at >= %s", (bs,)).fetchall()}
    yt = {r["id"]: _yt_item(r, ys) for r in conn.execute(f"SELECT {YT_COLS} FROM youtube_videos WHERE last_seen_at >= %s", (ys,)).fetchall()}
    paired = {p["bilibili"]: p["youtube"] for p in video_pairs(sconn)}
    used = set()
    works = []
    for bvid, b in bili.items():
        y = yt.get(paired.get(bvid, ""))
        if y:
            used.add(y["id"])
        works.append({"bilibili": b, "youtube": y})
    works += [{"bilibili": None, "youtube": y} for i, y in yt.items() if i not in used]
    return works


def video(conn, sconn, vid: str) -> dict:
    """一条视频作品：vid 是 B站的视频号（BV 开头）或 YouTube 的视频号（11 位），配了对的两份都给。另加 collections：B站那一份所在的合集和系列。
    已经删了的也给（gone 是 true），两边都没有回 404。"""
    if BVID.match(vid):
        bvid, ytid = vid, next((p["youtube"] for p in video_pairs(sconn) if p["bilibili"] == vid), None)
    elif YTID.match(vid):
        ytid, bvid = vid, next((p["bilibili"] for p in video_pairs(sconn) if p["youtube"] == vid), None)
    else:
        raise ApiError(404, "not_found")
    b = conn.execute(f"SELECT {BILI_COLS} FROM bilibili_videos WHERE bvid = %s", (bvid,)).fetchone() if bvid else None
    y = conn.execute(f"SELECT {YT_COLS} FROM youtube_videos WHERE id = %s", (ytid,)).fetchone() if ytid else None
    if (BVID.match(vid) and not b) or (YTID.match(vid) and not y):
        raise ApiError(404, "not_found")
    collections = []
    if b:
        since = _bili_collections_since(conn)
        collections = [_bili_collection_item(r, since) for r in conn.execute(
            f"SELECT {BILI_COLLECTION_COLS} FROM bilibili_collections WHERE videos ? %s AND last_seen_at >= %s ORDER BY position, id",
            (b["bvid"], since)).fetchall()]
    return {"bilibili": _bili_item(b, _bili_since(conn)) if b else None, "youtube": _yt_item(y, _yt_since(conn)) if y else None,
            "collections": collections}


def flickr_collections(conn) -> dict:
    """所有者的合集，整棵树：每个合集带直接放在里面的相册（摘要，跟 /v1/flickr/albums 的条目一样）和子合集。
    已经删了的合集和相册不给。"""
    since = int(store.kv_get(conn, "flickr:collections_last_full_list_at", "0"))
    rows = conn.execute(
        "SELECT id, owner, parent_id, position, title, description, albums, icon_large, icon_small FROM flickr_collections"
        " WHERE last_seen_at >= %s ORDER BY position, id",
        (since,),
    ).fetchall()
    album_ids = sorted({a for r in rows for a in r["albums"]})
    asince = _albums_since(conn)
    arows = conn.execute(f"SELECT {ALBUM_COLS} FROM flickr_albums WHERE id = ANY(%s) AND last_seen_at >= %s",
                         (album_ids, asince)).fetchall()
    covers = _covers(conn, arows)
    albums = {r["id"]: _album_item(r, covers, asince) for r in arows}
    nodes = {r["id"]: {
        "id": r["id"],
        "title": r["title"],
        "description": r["description"],
        "icon": r["icon_large"] or None,
        # 合集号是「数字-数字」，Flickr 上的地址用后一段。
        "url": f"https://www.flickr.com/photos/{r['owner']}/collections/{r['id'].split('-')[-1]}",
        "albums": [albums[a] for a in r["albums"] if a in albums],
        "collections": [],
    } for r in rows}
    top = []
    for r in rows:
        parent = nodes.get(r["parent_id"]) if r["parent_id"] else None
        (parent["collections"] if parent else top).append(nodes[r["id"]])
    return {"items": top}


IG_COLS = "id, shortcode, media, caption, permalink, posted_at, children, last_seen_at"
IG_MEDIA = {"IMAGE": "photo", "VIDEO": "video", "CAROUSEL_ALBUM": "carousel"}


def _ig_since(conn) -> int:
    return int(store.kv_get(conn, "instagram:last_full_list_at", "0"))


def _ig_files(conn, rows: list[dict]) -> dict[str, dict]:
    """这些帖子用到的图（帖子自己的封面、轮播里每一张）的尺寸；还没下载下来的没有。"""
    ids = [r["id"] for r in rows] + [c["id"] for r in rows for c in r["children"]]
    if not ids:
        return {}
    return {f["id"]: {"width": f["width"], "height": f["height"]}
            for f in conn.execute("SELECT id, width, height FROM instagram_files WHERE id = ANY(%s)", (ids,)).fetchall()}


def _ig_item(row: dict, files: dict, since: int) -> dict:
    """一条帖子。cover 是帖子自己的封面（视频是它的缩略图），images 是要翻着看的每一张：轮播里的每一张，其余只有封面一张；
    每张的图经 /v1/instagram/images/{id} 取，还没下载下来的 width、height 是 null、available 是 false。"""
    def img(i: str, media: str) -> dict:
        f = files.get(i)
        return {"id": i, "media": media, "available": f is not None, "width": f and f["width"], "height": f and f["height"]}
    kind = IG_MEDIA.get(row["media"], "photo")
    cover = img(row["id"], "video" if kind == "video" else "photo")
    images = [img(c["id"], IG_MEDIA.get(c["media"], "photo")) for c in row["children"]] if kind == "carousel" and row["children"] else [cover]
    return {
        "id": row["id"], "shortcode": row["shortcode"], "media": kind, "caption": row["caption"], "url": row["permalink"],
        "posted_at": iso(row["posted_at"]), "cover": cover, "images": images, "gone": row["last_seen_at"] < since,
    }


def _ig_items(conn, rows: list[dict]) -> list[dict]:
    files, since = _ig_files(conn, rows), _ig_since(conn)
    return [_ig_item(r, files, since) for r in rows]


def instagram_random(conn, q: dict) -> dict:
    """所有者的 Instagram 帖子里随机抽 n 条（不含已经不在了的，也不含封面还没下载下来的）。media=photo、video、carousel 可以只要几种。"""
    n = _int_param(q, "n", "20", 1, MAX_RANDOM)
    media = [m for v in q.get("media", []) for m in v.split(",") if m]
    if any(m not in IG_MEDIA.values() for m in media):
        raise ApiError(400, "bad_media", f"media 只能是 {', '.join(IG_MEDIA.values())}")
    where, params = ["last_seen_at >= %s", "id IN (SELECT id FROM instagram_files)"], [_ig_since(conn)]
    if media:
        where.append("media = ANY(%s)")
        params.append([k for k, v in IG_MEDIA.items() if v in media])
    rows = conn.execute(f"SELECT {IG_COLS} FROM instagram_media WHERE {' AND '.join(where)} ORDER BY random() LIMIT %s",
                        params + [n]).fetchall()
    return {"items": _ig_items(conn, rows)}


def instagram_posts(conn, q: dict) -> dict:
    """帖子按发布时间新到旧，游标翻页。"""
    limit = _int_param(q, "limit", "50", 1, MAX_LIMIT)
    where, params = [], []
    if _one(q, "include_gone", "0") != "1":
        where.append("last_seen_at >= %s")
        params.append(_ig_since(conn))
    total = conn.execute("SELECT COUNT(*) AS n FROM instagram_media" + (" WHERE " + " AND ".join(where) if where else ""),
                         params).fetchone()["n"]
    cursor = _one(q, "cursor", "")
    if cursor:
        value, row_id = _decode_cursor(cursor, "posted")
        where.append("(posted_at, id) < (%s, %s)")
        params += [value, row_id]
    rows = conn.execute(f"SELECT {IG_COLS} FROM instagram_media" + (" WHERE " + " AND ".join(where) if where else "")
                        + " ORDER BY posted_at DESC, id DESC LIMIT %s", params + [limit + 1]).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": _ig_items(conn, rows),
            "next_cursor": _encode_cursor("posted", rows[-1]["posted_at"], rows[-1]["id"]) if more else None, "total": total}


def instagram_post(conn, shortcode: str) -> dict:
    """一条帖子，按 shortcode 找。已经不在了的也给，gone 是 true；没有的回 404。"""
    row = conn.execute(f"SELECT {IG_COLS} FROM instagram_media WHERE shortcode = %s", (shortcode,)).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    return _ig_items(conn, [row])[0]


def instagram_image(conn, file_id: str) -> tuple[bytes, str]:
    """下载下来的一张图，只给还是现有帖子里的（帖子自己的封面、轮播里的某一张，已经不在了的不给）。"""
    row = conn.execute(
        "SELECT f.data, f.mime FROM instagram_files f WHERE f.id = %s AND EXISTS (SELECT 1 FROM instagram_media m"
        " WHERE m.last_seen_at >= %s AND (m.id = f.id OR m.children @> jsonb_build_array(jsonb_build_object('id', f.id))))",
        (file_id, _ig_since(conn))).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    return bytes(row["data"]), row["mime"]


def _cm_since(conn) -> int:
    return int(store.kv_get(conn, "commons:last_full_list_at", "0"))


def _cm_pages(row: dict) -> list[dict]:
    """用到这个文件的 Wikipedia 条目页：Commons 记的（usage）有就用它，没有（视频常常是外链不是嵌入）才用搜到核对过的（linked）。
    config.json 的 commons.prefer_wikis 里的版本排在前面，其余按域名、标题。"""
    pages = row["usage"] or row["linked"] or []
    prefer = [str(w) for w in cfg("commons", "prefer_wikis") or []]
    return sorted(pages, key=lambda p: (prefer.index(p["wiki"]) if p["wiki"] in prefer else len(prefer), p["wiki"], p["title"]))


def commons_image(conn, file_id: str) -> tuple[bytes, str]:
    """下载下来的缩略图，只给现在还有页面在用的文件的。"""
    if not file_id.isdigit():
        raise ApiError(404, "not_found")
    row = conn.execute(
        "SELECT thumb, thumb_mime FROM commons_files WHERE id = %s AND last_seen_at >= %s AND thumb IS NOT NULL"
        " AND (jsonb_array_length(usage) > 0 OR jsonb_array_length(linked) > 0)", (int(file_id), _cm_since(conn))).fetchone()
    if not row:
        raise ApiError(404, "not_found")
    return bytes(row["thumb"]), row["thumb_mime"]


GH_SHOWN_KEY = "github:shown"


def _gh_shown(sconn) -> set[int]:
    """这个站点的后台勾选的仓库（GitHub 的仓库号，改了名不变）；还没存过就是一个都没勾。"""
    saved = store.kv_get(sconn, GH_SHOWN_KEY)
    return set(json.loads(saved)) if saved else set()


def _gh_item(r: dict) -> dict:
    org = str(cfg("github", "org") or "")
    return {
        "id": r["id"], "name": r["name"], "description": r["description"], "language": r["language"], "homepage": r["homepage"],
        "topics": r["topics"], "stars": r["stars"], "fork": r["fork"], "archived": r["archived"], "empty": r["size"] == 0,
        "created_at": iso(r["created_at"] or None), "pushed_at": iso(r["pushed_at"] or None), "url": f"https://github.com/{org}/{r['name']}",
        "commits": [{"sha": c["sha"], "message": c["message"], "date": iso(c["date"] or None), "branch": c.get("branch", "")} for c in r["commits"] or []],
    }


def admin_github(conn, sconn) -> dict:
    """后台「内容」的「兴趣」Tab：全部还在的公开仓库（最近推送过的在前），shown 是这个站点勾选了没有。"""
    picked = _gh_shown(sconn)
    return {"items": [{**_gh_item(r), "shown": r["id"] in picked} for r in items.github_rows(conn)]}


def set_github_shown(conn, sconn, body: dict) -> dict:
    """后台保存「兴趣」Tab：body 是 {"ids": [仓库号, …]}，整个换掉这个站点的勾选。只认现在还在的仓库，有不认识的就整个拒绝。"""
    ids = body.get("ids")
    if not isinstance(ids, list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in ids) or len(ids) > 5000:
        raise inhouse_api.BadShown("bad_ids", "要是 {\"ids\": [仓库号, …]}")
    live = {r["id"] for r in items.github_rows(conn)}
    unknown = [x for x in ids if x not in live]
    if unknown:
        raise inhouse_api.BadShown("unknown_repo", f"没有这些仓库：{', '.join(map(str, unknown[:5]))}")
    ids = sorted(set(ids))
    store.kv_set(sconn, GH_SHOWN_KEY, json.dumps(ids))
    return {"ids": ids}


def _wx_since(conn) -> int:
    return int(store.kv_get(conn, "wechat:last_full_list_at", "0"))


WX_SHOWN_KEY = "wechat:shown"
WX_DATES_KEY = "wechat:dates"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _wx_rows(conn) -> list[dict]:
    """公众号现在还在的文章（不含删了的、已经不在列表里的、没有原文地址的），新到旧。"""
    return conn.execute(
        "SELECT id, title, author, digest, url, created_at, source FROM wechat_articles"
        " WHERE last_seen_at >= %s AND NOT is_deleted AND url <> '' ORDER BY created_at DESC, id DESC", (_wx_since(conn),)).fetchall()


def _wx_shown(sconn) -> set[str]:
    """这个站点的后台勾选的公众号文章（文章号）；还没存过就是一篇都没勾。"""
    saved = store.kv_get(sconn, WX_SHOWN_KEY)
    return set(json.loads(saved)) if saved else set()


def _wx_dates(sconn) -> dict[str, str]:
    """这个站点的后台给公众号文章填的发布日（文章号 → YYYY-MM-DD）。接口只给最后修改时间，真实发布日只有所有者对着文章页填。"""
    saved = store.kv_get(sconn, WX_DATES_KEY)
    return json.loads(saved) if saved else {}


def _wx_item(r: dict, dates: dict) -> dict:
    # created_at 是素材库给的最后修改时间；published_on 是所有者填的发布日（北京时间的日期），没填是 null，页面上有它就用它。
    return {"id": r["id"], "title": r["title"], "author": r["author"], "digest": r["digest"], "url": r["url"],
            "created_at": iso(r["created_at"]), "published_on": dates.get(r["id"]), "source": r["source"]}


def wechat_articles(conn, sconn) -> dict:
    """公众号文章里这个站点后台勾选了的（所有者定的：只从勾选的里挑选、显示），新到旧。不带正文：文章在腾讯那边看，本站只在首页放一格、点了直接过去。
    每条：id、title、author、digest（摘要，可能是空）、url（公众号上的原文地址）、created_at（ISO；素材库里的图文只有最后修改时间）、
    published_on（所有者填的发布日，没填是 null）、source（publish / material）。"""
    picked, dates = _wx_shown(sconn), _wx_dates(sconn)
    return {"items": [_wx_item(r, dates) for r in _wx_rows(conn) if r["id"] in picked]}


def admin_wechat(conn, sconn) -> dict:
    """后台「内容」的「动态」Tab 里公众号那一页：全部文章（新到旧），shown 是这个站点勾选了没有，published_on 是填的发布日。"""
    picked, dates = _wx_shown(sconn), _wx_dates(sconn)
    return {"items": [{**_wx_item(r, dates), "shown": r["id"] in picked} for r in _wx_rows(conn)]}


def set_wechat_shown(conn, sconn, body: dict) -> dict:
    """后台保存公众号这一页：body 是 {"ids": [勾选的文章号, …], "dates": {文章号: "YYYY-MM-DD", …}}，整个换掉这个站点的勾选和发布日
    （dates 可以不给，不给就是一篇都没填；填了空串的当没填）。只认现在还在的文章，有不认识的、日期不是真实的日子，就整个拒绝。"""
    ids, dates = body.get("ids"), body.get("dates", {})
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids) or len(ids) > 5000:
        raise inhouse_api.BadShown("bad_ids", "要是 {\"ids\": [文章号, …], \"dates\": {文章号: \"YYYY-MM-DD\"}}")
    if not isinstance(dates, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in dates.items()):
        raise inhouse_api.BadShown("bad_dates", "dates 要是 {文章号: \"YYYY-MM-DD\"}")
    live = {r["id"] for r in _wx_rows(conn)}
    unknown = [x for x in [*ids, *dates] if x not in live]
    if unknown:
        raise inhouse_api.BadShown("unknown_article", f"没有这些公众号文章：{', '.join(unknown[:5])}")
    for k, v in dates.items():
        if not v:
            continue
        try:
            if not DATE_RE.match(v):
                raise ValueError
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError:
            raise inhouse_api.BadShown("bad_date", f"文章 {k} 的发布日 {v!r} 不是 YYYY-MM-DD 的真实日期")
    ids = sorted(set(ids))
    dates = {k: v for k, v in sorted(dates.items()) if v}
    store.kv_set(sconn, WX_SHOWN_KEY, json.dumps(ids))
    store.kv_set(sconn, WX_DATES_KEY, json.dumps(dates))
    return {"ids": ids, "dates": dates}


def douban_cover(conn, work_id: str, file: str) -> bytes:
    """一部作品的封面 JPEG。路径里的文件名要和现在存着的一致，豆瓣换过封面的旧地址回 404。"""
    row = conn.execute("SELECT cover, cover_fetched FROM douban_works WHERE id = %s", (work_id,)).fetchone()
    if not row or row["cover"] is None or row["cover_fetched"] != file:
        raise ApiError(404, "not_found")
    return bytes(row["cover"])


def status(conn, sconn) -> dict:
    """内容的条数和抓取任务的状态看数据源库；访问数看这个站点的库。"""
    gone_before = _gone_before(conn)
    by_type = {
        r["content_type"]: r["n"]
        for r in conn.execute(
            "SELECT content_type, COUNT(*) AS n FROM zhihu_contents WHERE last_seen_at >= %s GROUP BY 1",
            (gone_before,),
        ).fetchall()
    }
    c = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE last_seen_at < %s) AS gone, "
        "COUNT(*) FILTER (WHERE last_seen_at >= %s AND body IS NOT NULL) AS with_body FROM zhihu_contents",
        (gone_before, gone_before),
    ).fetchone()
    w = conn.execute("SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE is_quote) AS q FROM weibo_posts").fetchone()
    d = conn.execute(
        "SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE cover_file IS NOT NULL AND cover_fetched = cover_file) AS covers"
        " FROM douban_works WHERE last_seen_at >= %s",
        (int(store.kv_get(conn, "douban:last_full_list_at", "0")),),
    ).fetchone()
    vs = {r["host"]: {"total": r["n"], "last_24h": r["day"]} for r in sconn.execute(
        "SELECT host, COUNT(*) AS n, COUNT(*) FILTER (WHERE created_at >= %s) AS day FROM visits WHERE bot = 0 GROUP BY host",
        (now() - 86400,),
    ).fetchall()}
    rv = conn.execute(
        "SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE content IS NOT NULL) AS c FROM douban_reviews WHERE last_seen_at >= %s",
        (_reviews_since(conn),),
    ).fetchone()
    fl = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE media = 'photo') AS p, COUNT(*) FILTER (WHERE media = 'video') AS v FROM flickr_photos"
        " WHERE last_seen_at >= %s",
        (_flickr_since(conn),),
    ).fetchone()
    fa = conn.execute("SELECT COUNT(*) AS n FROM flickr_albums WHERE last_seen_at >= %s", (_albums_since(conn),)).fetchone()
    bv = conn.execute("SELECT COUNT(*) AS n FROM bilibili_videos WHERE last_seen_at >= %s", (_bili_since(conn),)).fetchone()
    yv = conn.execute("SELECT COUNT(*) AS n FROM youtube_videos WHERE last_seen_at >= %s", (_yt_since(conn),)).fetchone()
    ig = conn.execute("SELECT COUNT(*) AS n FROM instagram_media WHERE last_seen_at >= %s", (_ig_since(conn),)).fetchone()
    cm = conn.execute("SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE jsonb_array_length(usage) > 0 OR jsonb_array_length(linked) > 0) AS used"
                      " FROM commons_files WHERE last_seen_at >= %s", (_cm_since(conn),)).fetchone()
    gh_rows = items.github_rows(conn)
    wx = conn.execute("SELECT COUNT(*) AS n FROM wechat_articles WHERE last_seen_at >= %s AND NOT is_deleted",
                      (int(store.kv_get(conn, "wechat:last_full_list_at", "0")),)).fetchone()
    bc = conn.execute("SELECT COUNT(*) AS n FROM bilibili_collections WHERE last_seen_at >= %s",
                      (_bili_collections_since(conn),)).fetchone()
    fc = conn.execute("SELECT COUNT(*) AS n FROM flickr_collections WHERE last_seen_at >= %s",
                      (int(store.kv_get(conn, "flickr:collections_last_full_list_at", "0")),)).fetchone()
    wp = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE kind = 'post') AS posts, COUNT(*) FILTER (WHERE kind = 'page') AS pages, COUNT(DISTINCT site) AS sites"
        " FROM wordpress_posts WHERE last_seen_at >= %s",
        (int(store.kv_get(conn, "wordpress:last_full_list_at", "0")),)).fetchone()
    picked = inhouse_api.shown(sconn)
    wp_shown = sum(1 for r in conn.execute("SELECT site, id FROM wordpress_posts WHERE kind = 'post' AND last_seen_at >= %s",
                                            (int(store.kv_get(conn, "wordpress:last_full_list_at", "0")),)).fetchall()
                   if (r["site"], r["id"]) in picked)
    mw_since = int(store.kv_get(conn, "mediawiki:last_full_list_at", "0"))
    mw = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE ns = 0 AND redirect_to IS NULL) AS pages, COUNT(*) FILTER (WHERE ns = 14) AS categories"
        " FROM mediawiki_pages WHERE last_seen_at >= %s", (mw_since,)).fetchone()
    mf = conn.execute("SELECT COUNT(*) AS n FROM mediawiki_files WHERE last_seen_at >= %s", (mw_since,)).fetchone()
    return {
        "zhihu": {
            "total": sum(by_type.values()),
            "by_type": by_type,
            "with_body": c["with_body"],
            "gone": c["gone"],
            "last_full_list_at": iso(gone_before) if gone_before else None,
        },
        "weibo": {"total": w["n"], "quotes": w["q"]},
        "douban": {"works": d["n"], "covers": d["covers"]},
        "douban_reviews": {"total": rv["n"], "with_content": rv["c"]},
        "flickr": {"photos": fl["p"], "videos": fl["v"], "albums": fa["n"], "collections": fc["n"]},
        "bilibili": {"videos": bv["n"], "collections": bc["n"]},
        "youtube": {"videos": yv["n"]},
        # 视频（B站、YouTube、知乎视频）现在在不在网站上显示（config.json 的 videos.on_site，不管显示不显示都照常抓取）。
        "videos_on_site": videos_on(),
        "instagram": {"posts": ig["n"]},
        # Wikimedia Commons：账号上传的文件，used 是现在还有 Wikipedia 页面在用的（首页「影像」栏只放这些）。
        "commons": {"files": cm["n"], "used": cm["used"]},
        "wechat": {"articles": wx["n"], "shown": sum(1 for r in _wx_rows(conn) if r["id"] in _wx_shown(sconn))},
        # GitHub：组织的公开仓库，shown 是这个站点勾选了、首页「兴趣」栏列的。
        "github": {"repos": len(gh_rows), "shown": sum(1 for r in gh_rows if r["id"] in _gh_shown(sconn))},
        # 所有者自己的两个编辑后台：WordPress 各站点已发布的文章和页面、这个站点勾选了几篇，维基的正文页面（不算重定向）、分类、
        # 上传的文件和现在在不在网站上显示。
        "wordpress": {"posts": wp["posts"], "pages": wp["pages"], "sites": wp["sites"], "shown": wp_shown},
        "mediawiki": {"pages": mw["pages"], "categories": mw["categories"], "files": mf["n"], "on_site": inhouse_api.wiki_on()},
        # 这个站点的库里按主机名分开（预览站每次发布另有一个地址）。
        "visits": vs,
        # 对话框：机器人和绑定、能不能用（ready），这个站点的对话数、近 24 小时的消息数。
        "chat": chat.status(conn, sconn),
        # 抓取进程写在数据源库 kv 里的各任务状态，含它自己的心跳（store）。
        "jobs": store.job_statuses(conn),
    }


def crawler(method: str, path: str, body: dict | None = None, raw: tuple[bytes, str] | None = None, timeout: int = 20) -> tuple[int, dict]:
    """转话给抓取进程的内网接口。暗号是抓取进程启动时写进数据源库 kv 的，每次现读。
    body 按 JSON 发；raw 是原样发的（内容, Content-Type），转邮件用。"""
    with store.connect() as conn:
        token = store.kv_get(conn, "inbox_token")
    if not token:
        raise ApiError(503, "crawler_not_ready", "抓取进程还没开内网接口")
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if raw is not None:
        data, headers["Content-Type"] = raw
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(cfg("inbox", "url").rstrip("/") + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {"error": "crawler_error"}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise ApiError(502, "crawler_unreachable", "连不上抓取进程")


def chat_forward(thread: str, text: str, mail_to: str = "") -> int:
    """对话框里的一条消息经抓取进程的机器人转给所有者，返回它在 Telegram 上的号。"""
    code, out = crawler("POST", "/chat/send", {"thread": thread, "text": text, "mail_to": mail_to})
    if code == 200 and isinstance(out.get("message_id"), int):
        return out["message_id"]
    raise chat.ForwardFailed(str(out.get("error") or "crawler_error"), str(out.get("message") or ""))


def verify_send(to: str, subject: str, text: str) -> None:
    """邮箱验证信经抓取进程发出去（发信的钥匙在那边）。"""
    code, out = crawler("POST", "/mail/verify", {"to": to, "subject": subject, "text": text}, timeout=40)
    if code != 200:
        raise verify.SendFailed(str(out.get("message") or out.get("error") or "crawler_error"))


def path_for_log(path: str) -> str:
    """验证链接里的随机串不进日志。"""
    return "/<验证链接>" if verify.TOKEN_RE.match(path[1:]) else path


@contextmanager
def site_db(site: str):
    """这个站点的库。还没配就拒绝，不退回去用别的库。"""
    try:
        sconn = store.connect_site(site)
    except store.NoSiteDB:
        raise ApiError(503, "site_db_not_configured", f"{site} 站点的库还没配")
    with sconn:
        yield sconn


def videos_on() -> bool:
    return bool(cfg("videos", "on_site"))


def route(conn, parts: list[str], q: dict, site: str) -> dict:
    if parts == ["v1", "zhihu", "contents"]:
        return list_contents(conn, q)
    if len(parts) == 5 and parts[:3] == ["v1", "zhihu", "contents"] and parts[3] in TYPES:
        return get_content(conn, parts[3], parts[4])
    if parts == ["v1", "douban", "works"]:
        with site_db(site) as sconn:
            return douban_works(conn, featured_ids(sconn), showcase(sconn))
    if parts == ["v1", "douban", "photos"]:
        return douban_photos(conn)
    if len(parts) == 4 and parts[:3] == ["v1", "douban", "reviews"]:
        return douban_review(conn, parts[3])
    if parts == ["v1", "home"]:
        # 首页各栏现场选取的结果（home.py）：region 是访客所在地区，section 给了就只选那一栏。
        with site_db(site) as sconn:
            try:
                return home.home(conn, sconn, region=(q.get("region") or [None])[-1] or None, only=(q.get("section") or [None])[-1] or None)
            except home.UnknownSection:
                raise ApiError(404, "not_found")
    if parts == ["v1", "instagram", "random"]:
        return instagram_random(conn, q)
    if parts == ["v1", "instagram", "posts"]:
        return instagram_posts(conn, q)
    if len(parts) == 4 and parts[:3] == ["v1", "instagram", "posts"]:
        return instagram_post(conn, parts[3])
    if len(parts) >= 3 and parts[:1] == ["v1"] and parts[1] == "piwigo":
        if parts[2:] == ["random"]:
            return flickr_random(conn, q, "piwigo")
        if parts[2:] == ["albums"]:
            return flickr_albums(conn, q, "piwigo")
        if len(parts) == 4 and parts[2] == "albums":
            return flickr_album(conn, parts[3], q, "piwigo")
        if len(parts) == 4 and parts[2] == "collections":
            return piwigo_collection(conn, parts[3])
        if len(parts) == 4 and parts[2] == "photos":
            return flickr_photo(conn, parts[3], "piwigo")
        if len(parts) == 5 and parts[2] == "photos" and parts[4] == "stream":
            return flickr_stream(conn, parts[3], q, "piwigo")
        raise ApiError(404, "not_found")
    if parts == ["v1", "flickr", "random"]:
        return flickr_random(conn, q)
    if parts == ["v1", "flickr", "photos"]:
        return flickr_photos(conn, q)
    if len(parts) == 4 and parts[:3] == ["v1", "flickr", "photos"]:
        return flickr_photo(conn, parts[3])
    if len(parts) == 5 and parts[:3] == ["v1", "flickr", "photos"] and parts[4] == "stream":
        return flickr_stream(conn, parts[3], q)
    if parts == ["v1", "flickr", "albums"]:
        return flickr_albums(conn, q)
    if len(parts) == 4 and parts[:3] == ["v1", "flickr", "albums"]:
        return flickr_album(conn, parts[3], q)
    if parts == ["v1", "flickr", "collections"]:
        return flickr_collections(conn)
    if parts[:2] in (["v1", "videos"], ["v1", "bilibili"]):
        # 视频（B站、YouTube、知乎视频）暂时不在网站上显示（所有者 2026-11-24 定的，照常抓取）：config.json 的 videos.on_site 是 false 时，
        # 列表是空的、单个视频和合集回 404，每次请求现读（首页的视频、知乎视频条目在 items.py 里看同一个开关）。后台的视频对照表（/v1/admin/video-pairs）不受影响。
        if not videos_on():
            single = ((len(parts) == 3 and parts[:2] == ["v1", "videos"] and parts[2] != "pairs")
                      or (len(parts) == 4 and parts[:2] == ["v1", "bilibili"]))
            if single:
                raise ApiError(404, "not_found")
            return {"pairs": []} if parts == ["v1", "videos", "pairs"] else {"items": []}
    if parts == ["v1", "bilibili", "random"]:
        return bilibili_random(conn, q)
    if len(parts) == 4 and parts[:3] == ["v1", "bilibili", "videos"]:
        return bilibili_video(conn, parts[3])
    if parts == ["v1", "bilibili", "collections"]:
        return bilibili_collections(conn)
    if len(parts) == 4 and parts[:3] == ["v1", "bilibili", "collections"]:
        return bilibili_collection(conn, parts[3])
    if parts == ["v1", "videos", "pairs"]:
        with site_db(site) as sconn:
            return {"pairs": video_pairs(sconn)}
    if len(parts) == 3 and parts[:2] == ["v1", "videos"]:
        with site_db(site) as sconn:
            return video(conn, sconn, parts[2])
    if parts == ["v1", "thoughts", "zhihu"]:
        with site_db(site) as sconn:
            return zhihu_thoughts(conn, sconn)
    if parts == ["v1", "status"]:
        with site_db(site) as sconn:
            return status(conn, sconn)
    if parts == ["v1", "chat", "ready"]:
        return {"ready": chat.ready(conn)}
    # 中枢在 https://w3id.org/influencial/ns 发布的词表（前端 pages/ns.ts 取这一份）：只有我们自己定义的那些词，
    # 用的人写成 ["https://www.w3.org/ns/activitystreams", "https://w3id.org/influencial/ns"]。
    if parts == ["v1", "one", "context"]:
        # 过渡用：还没重新发布的中枢前端取的是这个地址，给它改名前的写法（前缀 one、命名空间在中枢域名下）。
        # 中枢发过新构建以后删掉。
        text = json.dumps(vocab.CONTEXT[1]).replace(vocab.NS, str(cfg("federation", "hub")) + "/ns#").replace("influencial", "one")
        return {"@context": json.loads(text)}
    if parts == ["v1", "vocab", "context"]:
        return {"@context": vocab.CONTEXT[1]}
    try:
        if parts == ["v1", "wordpress", "sites"]:
            return inhouse_api.wp_sites(conn)
        if parts == ["v1", "wordpress", "posts"]:
            with site_db(site) as sconn:
                return inhouse_api.wp_posts(conn, sconn, q)
        if len(parts) == 5 and parts[:3] == ["v1", "wordpress", "posts"]:
            with site_db(site) as sconn:
                return inhouse_api.wp_post(conn, sconn, unquote(parts[3]), parts[4])
        if parts == ["v1", "mediawiki", "pages"]:
            return inhouse_api.mw_pages(conn, q)
        if len(parts) >= 4 and parts[:3] == ["v1", "mediawiki", "pages"]:
            with site_db(site) as sconn:
                return inhouse_api.mw_page(conn, sconn, unquote("/".join(parts[3:])))
    except inhouse_api.NotFound:
        raise ApiError(404, "not_found")
    raise ApiError(404, "not_found")


class Handler(BaseHTTPRequestHandler):
    server_version = "influencial"
    sys_version = ""
    timeout = 30

    def parse_request(self):
        self._started, self._site = time.monotonic(), ""
        return super().parse_request()

    def do_GET(self):
        self._handle()

    def do_HEAD(self):
        # 有些探活工具只发 HEAD；按 GET 处理，只是不发正文。
        self._handle(body=False)

    def do_PUT(self):
        self._write()

    def do_POST(self):
        self._write()

    def _write(self):
        """后台的写接口：PUT /v1/admin/featured（代表作品）、PUT /v1/admin/video-pairs（视频配对）、
        PUT /v1/admin/thoughts（思想栏的知乎摘录）、PUT /v1/admin/wordpress（WordPress 一个站点勾选的文章）、POST /v1/admin/visits（记一次访问）、
        PUT /v1/admin/visits/<id>（页面脚本回报的补进那次访问）、PUT /v1/admin/creds/<编号>（填一样凭据）、
        POST /v1/admin/login/bilibili（要一个 B站登录二维码）、POST /v1/admin/telegram/pair（对话框机器人的绑定暗号），这三个转给抓取进程；
        POST /v1/admin/chat（访客在对话框里发的一条消息，见 chat.py）、
        PUT /v1/admin/forward（填 GA4 的衡量 ID 和 secret）、POST /v1/admin/forward/check（拿 GA4 的校验接口核一遍，见 forward.py）。"""
        self._with_body = True
        try:
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            if self.command == "POST" and parts == ["v1", "mail", "inbound"]:
                return self._mail_inbound()
            site = self._auth(admin=True)
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "bad_length")
            if not 0 < n <= MAX_BODY:
                raise ApiError(400, "bad_length", f"请求体要在 1 到 {MAX_BODY} 字节之间")
            try:
                body = json.loads(self.rfile.read(n))
            except ValueError:
                raise ApiError(400, "bad_json")
            if not isinstance(body, dict):
                raise ApiError(400, "bad_json", "请求体要是 JSON 对象")
            route_ = (self.command, tuple(parts[:4]))
            code = 200
            try:
                if route_ == ("PUT", ("v1", "admin", "featured")):
                    with store.connect() as conn, site_db(site) as sconn:
                        out = set_featured(conn, sconn, body)
                    log(f"api: {site} 站点的后台改了代表作品")
                elif route_ == ("PUT", ("v1", "admin", "video-pairs")):
                    with store.connect() as conn, site_db(site) as sconn:
                        out = set_video_pairs(conn, sconn, body)
                    log(f"api: {site} 站点的后台改了视频对照表（{len(out['pairs'])} 对）")
                elif route_ == ("PUT", ("v1", "admin", "thoughts")):
                    with store.connect() as conn, site_db(site) as sconn:
                        out = set_zhihu_thoughts(conn, sconn, body)
                    log(f"api: {site} 站点的后台改了思想栏的知乎摘录（{len(out['items'])} 条）")
                elif route_ == ("PUT", ("v1", "admin", "wechat")):
                    with store.connect() as conn, site_db(site) as sconn:
                        out = set_wechat_shown(conn, sconn, body)
                    log(f"api: {site} 站点的后台改了公众号勾选的文章（{len(out['ids'])} 篇）")
                elif route_ == ("PUT", ("v1", "admin", "github")):
                    with store.connect() as conn, site_db(site) as sconn:
                        out = set_github_shown(conn, sconn, body)
                    log(f"api: {site} 站点的后台改了 GitHub 勾选的仓库（{len(out['ids'])} 个）")
                elif route_ == ("PUT", ("v1", "admin", "wordpress")):
                    with store.connect() as conn, site_db(site) as sconn:
                        out = inhouse_api.set_wp_shown(conn, sconn, body)
                    log(f"api: {site} 站点的后台改了 WordPress /{out['site']} 勾选的文章（{len(out['ids'])} 篇）")
                elif route_ == ("POST", ("v1", "admin", "visits")):
                    with site_db(site) as sconn:
                        out = visits.create(sconn, body)
                    if site == "prod":   # 预览站的访问不算浏览次数
                        piwigo.count_visit(body.get("path"))
                elif route_ == ("POST", ("v1", "admin", "impressions")):
                    with site_db(site) as sconn:
                        out = visits.add_impressions(sconn, body)
                elif self.command == "PUT" and len(parts) == 4 and parts[:3] == ["v1", "admin", "visits"]:
                    with site_db(site) as sconn:
                        out = {"matched": visits.enrich(sconn, parts[3], body)}
                elif self.command == "PUT" and len(parts) == 4 and parts[:3] == ["v1", "admin", "creds"]:
                    code, out = crawler("PUT", f"/creds/{quote(parts[3], safe='')}", {"value": body.get("value")})
                    if code == 200:
                        log(f"api: {site} 站点的后台换了凭据 {parts[3]}")
                elif route_ == ("POST", ("v1", "admin", "login", "bilibili")):
                    code, out = crawler("POST", "/login/bilibili")
                elif route_ == ("POST", ("v1", "admin", "telegram", "pair")):
                    code, out = crawler("POST", "/telegram/pair")
                elif route_ == ("PUT", ("v1", "admin", "forward")):
                    forward.set_ga4(site, body.get("measurement_id"), body.get("api_secret"))
                    log(f"api: {site} 站点的后台改了 GA4 的设置")
                    out = {"ok": True}
                elif self.command == "POST" and parts == ["v1", "admin", "forward", "check"]:
                    with site_db(site) as sconn:
                        out = {"messages": forward.ga4_check(site, sconn)}
                elif route_ == ("POST", ("v1", "admin", "chat")):
                    with store.connect() as conn, site_db(site) as sconn:
                        out = chat.post(conn, sconn, site, body, chat_forward)
                elif route_ == ("POST", ("v1", "admin", "mail-verify")):
                    with site_db(site) as sconn:
                        out = verify.request(sconn, body, verify_send)
                else:
                    raise ApiError(404, "not_found")
            except chat.BadMessage as e:
                raise ApiError(400, "bad_message", str(e))
            except (chat.Limited, verify.Limited):
                raise ApiError(429, "rate_limited", "发得太多了，过一会儿再发")
            except chat.Unverified:
                raise ApiError(403, "unverified", "这个邮箱还没验证")
            except verify.BadRequest as e:
                raise ApiError(400, "bad_message", str(e))
            except verify.SendFailed as e:
                log(f"api: {site} 站点的一封验证信没发出去：{e}"[:300])
                raise ApiError(502, "upstream", str(e))
            except chat.ForwardFailed as e:
                if e.code != "chat_not_ready":
                    log(f"api: {site} 站点的一条消息没转出去：{e.code} {e.message}"[:300])
                raise ApiError(503 if e.code == "chat_not_ready" else 502, e.code, e.message)
            except visits.BadVisit as e:
                raise ApiError(400, "bad_visit", str(e))
            except forward.BadSetting as e:
                raise ApiError(400, "bad_setting", str(e))
            except forward.SendError as e:
                raise ApiError(502, "upstream", str(e))
            except inhouse_api.BadShown as e:
                raise ApiError(400, e.code, e.message)
            self._send(code, out, cache=False)
        except ApiError as e:
            self._send(e.status, {"error": e.code, "message": e.message}, cache=False)
        except Exception as e:
            log(f"api: {self.command} {urlparse(self.path).path} 出错 {e!r}")
            self._send(500, {"error": "internal"}, cache=False)

    def _verify_click(self, token: str) -> None:
        """GET /<随机串>（对外是 config.json 的 mail.verify_base 那个域名，不要令牌）：访客点开了邮箱验证链接。链接不带站点，两个站点库都问一下。
        只有 GET 算点开。"""
        message = None
        for site in store.SITES:
            try:
                with site_db(site) as sconn:
                    message = verify.click(sconn, token) if self.command == "GET" else None
            except ApiError:
                continue
            if message:
                break
        data = verify.page(message or verify.EXPIRED)
        self.send_response(200 if message else 404)
        for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                            ("X-Robots-Tag", "noindex"), ("Referrer-Policy", "no-referrer"),
                            ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")):
            self.send_header(name, value)
        self.end_headers()
        if getattr(self, "_with_body", True):
            self.wfile.write(data)

    def _handle(self, body: bool = True):
        self._with_body = body
        try:
            u = urlparse(self.path)
            parts = [p for p in u.path.split("/") if p]
            if parts == ["v1", "health"]:
                with store.connect() as conn:
                    conn.execute("SELECT 1")
                return self._send(200, {"ok": True}, cache=False)
            if len(parts) == 1 and verify.TOKEN_RE.match(parts[0]):
                return self._verify_click(parts[0])
            # 验证链接那个主机名只给验证链接用。
            if self.headers.get("Host", "").split(":")[0].lower() == urlparse(cfg("mail", "verify_base")).hostname:
                raise ApiError(404, "not_found")
            admin = parts[:2] == ["v1", "admin"]
            site = self._auth(admin=admin)
            if admin:
                if parts == ["v1", "admin", "video-pairs"]:
                    with store.connect() as conn, site_db(site) as sconn:
                        return self._send(200, admin_video_pairs(conn, sconn), cache=False)
                if parts == ["v1", "admin", "thoughts"]:
                    with store.connect() as conn, site_db(site) as sconn:
                        return self._send(200, {"items": _thought_items(conn, sconn)}, cache=False)
                if parts == ["v1", "admin", "wechat"]:
                    with store.connect() as conn, site_db(site) as sconn:
                        return self._send(200, admin_wechat(conn, sconn), cache=False)
                if parts == ["v1", "admin", "github"]:
                    with store.connect() as conn, site_db(site) as sconn:
                        return self._send(200, admin_github(conn, sconn), cache=False)
                if parts == ["v1", "admin", "wordpress"]:
                    with store.connect() as conn, site_db(site) as sconn:
                        return self._send(200, inhouse_api.admin_wp_posts(conn, sconn), cache=False)
                if parts == ["v1", "admin", "zhihu", "answers"]:
                    with store.connect() as conn, site_db(site) as sconn:
                        return self._send(200, admin_zhihu_answers(conn, sconn, parse_qs(u.query)), cache=False)
                if len(parts) == 5 and parts[:4] == ["v1", "admin", "zhihu", "answers"]:
                    with store.connect() as conn, site_db(site) as sconn:
                        return self._send(200, admin_zhihu_answer(conn, sconn, parts[4]), cache=False)
                if parts == ["v1", "admin", "creds"]:
                    return self._send(*crawler("GET", "/creds"), cache=False)
                if parts == ["v1", "admin", "chat"]:
                    with store.connect() as conn, site_db(site) as sconn:
                        try:
                            return self._send(200, chat.get(conn, sconn, site, parse_qs(u.query).get("c", [""])[-1]), cache=False)
                        except chat.NotFound:
                            raise ApiError(404, "not_found")
                if len(parts) == 5 and parts[:4] == ["v1", "admin", "login", "bilibili"]:
                    return self._send(*crawler("GET", f"/login/bilibili/{quote(parts[4], safe='')}"), cache=False)
                if parts == ["v1", "admin", "forward"]:
                    with site_db(site) as sconn:
                        return self._send(200, forward.status(sconn, site), cache=False)
                if parts == ["v1", "admin", "impressions"]:
                    q = parse_qs(u.query)
                    with site_db(site) as sconn:
                        try:
                            body = visits.impression_stats(sconn, q, self_host=q.get("selfHost", [""])[-1])
                        except visits.BadVisit as e:
                            raise ApiError(400, "bad_query", str(e))
                    return self._send(200, body, cache=False)
                if parts != ["v1", "admin", "stats"]:
                    raise ApiError(404, "not_found")
                q = parse_qs(u.query)
                with site_db(site) as sconn:
                    try:
                        body = visits.stats(sconn, q, self_host=q.get("selfHost", [""])[-1])
                    except visits.BadVisit as e:
                        raise ApiError(400, "bad_query", str(e))
                return self._send(200, body, cache=False)
            if len(parts) == 4 and parts[:3] == ["v1", "piwigo", "videos"]:
                with store.connect() as conn:
                    path = piwigo_video_path(conn, parts[3])
                return self._send_video(path)
            if len(parts) == 4 and parts[:3] == ["v1", "piwigo", "images"]:
                data, ctype, etag = piwigo_image(_piwigo_index_cached(), parts[3], parse_qs(u.query), self.headers.get("If-None-Match"))
                return self._send_bytes(data, ctype, etag)
            if len(parts) == 4 and parts[:3] == ["v1", "commons", "images"]:
                with store.connect() as conn:
                    data, ctype = commons_image(conn, parts[3])
                return self._send_bytes(data, ctype)
            if len(parts) == 4 and parts[:3] == ["v1", "instagram", "images"]:
                with store.connect() as conn:
                    data, ctype = instagram_image(conn, parts[3])
                return self._send_bytes(data, ctype)
            if parts[:3] == ["v1", "douban", "photos"] and len(parts) in (4, 5) and (len(parts) == 4 or parts[4] == "thumb"):
                with store.connect() as conn:
                    data = douban_photo_image(conn, parts[3], thumb=len(parts) == 5)
                return self._send_bytes(data, "image/jpeg")
            if len(parts) == 5 and parts[:3] == ["v1", "douban", "covers"]:
                with store.connect() as conn:
                    data = douban_cover(conn, parts[3], parts[4])
                return self._send_bytes(data, "image/jpeg")
            # 所有者自己的两个编辑后台正文里的图：WordPress 上传的 /v1/wordpress/uploads/…（只给这个站点勾选了的文章里用到的）、
            # 维基的文件 /v1/mediawiki/images/…（inhouse_api.py）。
            if len(parts) > 3 and parts[:3] in (["v1", "wordpress", "uploads"], ["v1", "mediawiki", "images"]):
                rest = unquote("/".join(parts[3:]))
                try:
                    with store.connect() as conn:
                        if parts[1] == "wordpress":
                            with site_db(site) as sconn:
                                data, ctype = inhouse_api.wp_upload(conn, sconn, rest)
                        else:
                            data, ctype = inhouse_api.mw_image(conn, rest)
                except inhouse_api.NotFound:
                    raise ApiError(404, "not_found")
                except inhouse.FetchError as e:
                    raise ApiError(502, "upstream", str(e))
                return self._send_bytes(data, ctype)
            with store.connect() as conn:
                body = route(conn, parts, parse_qs(u.query), site)
            # 随机结果、首页的现场选取每次都不一样，不给缓存头，免得被当成可复用的响应。
            self._send(200, body, cache=parts[-1] not in ("random", "home"))
        except ApiError as e:
            self._send(e.status, {"error": e.code, "message": e.message}, cache=False)
        except Exception as e:
            log(f"api: {self.command} {path_for_log(urlparse(self.path).path)} 出错 {e!r}")
            self._send(500, {"error": "internal"}, cache=False)

    def _mail_inbound(self) -> None:
        """POST /v1/mail/inbound?from=<信封发件人>：Worker（仓库的 mail/）交来一封发到 hi@ 的原始邮件，原样转给抓取进程（mail.py）。
        回 200 转好了；422 这封不转（Worker 回对方永久拒收）；别的（401、503、502……）Worker 让对方的邮件服务器稍后重发。"""
        tok = load_secrets().get(MAIL_TOKEN, "")
        if not tok:
            raise ApiError(503, "token_not_configured")
        if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {tok}".encode()):
            raise ApiError(401, "unauthorized")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad_length")
        limit = int(cfg("mail", "max_bytes"))
        if not 0 < n <= limit:
            # 太大的直接拒收：重发也还是这么大。
            raise ApiError(422 if n > limit else 400, "refused" if n > limit else "bad_length", "信太大了" if n > limit else "")
        raw = self.rfile.read(n)
        sender = (parse_qs(urlparse(self.path).query).get("from") or [""])[0][:300]
        code, out = crawler("POST", "/mail/send?" + urlencode({"from": sender}), raw=(raw, "message/rfc822"), timeout=300)
        if code == 200:
            return self._send(200, {"ok": True, "messages": out.get("messages")}, cache=False)
        if code == 422:
            raise ApiError(422, "refused", str(out.get("message") or ""))
        if code == 503:
            raise ApiError(503, str(out.get("error") or "crawler_not_ready"), str(out.get("message") or ""))
        raise ApiError(502, "upstream", str(out.get("message") or out.get("error") or ""))

    def _auth(self, admin: bool = False) -> str:
        """核令牌，返回令牌所属的站点。读令牌和管理令牌不通用。"""
        secrets = load_secrets()
        got = self.headers.get("Authorization", "").encode()
        tokens = {site: secrets.get(keys[1] if admin else keys[0], "") for site, keys in TOKENS.items()}
        tokens = {site: t for site, t in tokens.items() if t}
        if len(set(tokens.values())) < len(tokens):
            # 两个站点配成同一把令牌，分不出是谁，宁可拒绝也不让一个站点的数据写进另一个站点的库。
            raise ApiError(503, "token_misconfigured", "两个站点的令牌不能相同")
        for site, token in tokens.items():
            if hmac.compare_digest(got, f"Bearer {token}".encode()):
                self._site = site
                return site
        raise ApiError(401 if tokens else 503, "unauthorized" if tokens else "token_not_configured")

    def _send(self, code: int, obj: dict, cache: bool = True) -> None:
        # 统计结果里有 PG 的 numeric（Decimal），按数字输出。
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=float).encode()
        etag = '"' + hashlib.sha256(data).hexdigest()[:32] + '"'
        if cache and self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.end_headers()
            return
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if cache:
            # 数据每 6 小时才变一次，前端缓存几分钟无妨；带 ETag，过期了用 If-None-Match 问一下就行。
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, max-age=300")
        else:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if getattr(self, "_with_body", True):
            self.wfile.write(data)

    def _send_bytes(self, data: bytes | None, content_type: str, etag: str | None = None) -> None:
        # 封面地址里带着图床上的文件名，豆瓣换了封面地址就变，同一个地址的内容不会变，可以缓存很久。
        # 地址里不带版本的（Piwigo 的缩略图）给 ETag，data 是 None 表示对方手里那份还是这个版本。
        if data is None:
            self.send_response(304)
            self.send_header("ETag", etag)
            return self.end_headers()
        self.send_response(200)
        if etag:
            self.send_header("ETag", etag)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        if getattr(self, "_with_body", True):
            self.wfile.write(data)

    def _send_video(self, path: str) -> None:
        """边从 Piwigo 读边发，不整个读进内存；请求带 Range 就只发那一段（206）。"""
        try:
            upstream = piwigo.open_video(path, self.headers.get("Range"))
        except urllib.error.HTTPError:
            self.send_response(416)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        except piwigo.FetchError as e:
            log(f"api: piwigo 取视频失败：{e}")
            raise ApiError(502, "upstream") from None
        with upstream:
            self.send_response(upstream.status)
            for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                if upstream.headers.get(name):
                    self.send_header(name, upstream.headers[name])
            self.send_header("Cache-Control", "private, max-age=86400")
            self.end_headers()
            if getattr(self, "_with_body", True):
                try:
                    shutil.copyfileobj(upstream, self.wfile, 65536)
                except (BrokenPipeError, ConnectionResetError):
                    pass   # 播放器拖进度条会中途断开

    def log_request(self, code="-", size="-"):
        """请求日志：一个请求一行。记哪些看 config.json 的 api.log（现读）："all" 全记、"errors" 只记失败的、"off" 不记。
        只记路径、不记查询串（对话框的对话暗号在查询串里），验证链接的随机串也不记；探活成功的不记。"""
        try:
            mode = cfg("api", "log")
        except KeyError:
            mode = "all"
        status = int(code) if str(code).isdigit() else 0
        path = path_for_log(urlparse(getattr(self, "path", "")).path).encode("unicode_escape").decode()[:200]
        if mode == "off" or (mode == "errors" and status < 400) or (path == "/v1/health" and status < 400):
            return
        ms = int((time.monotonic() - getattr(self, "_started", time.monotonic())) * 1000)
        log(f"api: {getattr(self, 'command', None) or '-'} {path} {status} {ms}ms {getattr(self, '_site', '')}".rstrip())

    def log_message(self, fmt, *args):
        # http.server 自带的格式不用：请求日志在 log_request 里，程序出错在各处理函数里记。
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # 相册页一次要几百张小图，同时进来上百个连接；排队位置用默认的 5 个，排不进的要等一两秒重试，前端就超时了。
    request_queue_size = 512


def start(port: int | None = None) -> ThreadingHTTPServer:
    srv = Server(("0.0.0.0", PORT if port is None else port), Handler)
    threading.Thread(target=srv.serve_forever, name="api", daemon=True).start()
    log(f"api: 在 {srv.server_address[1]} 端口提供服务")
    return srv
