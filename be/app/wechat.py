"""微信公众号：所有者自己的认证号的文章（官方接口，api.weixin.qq.com）。

凭据是 AppID 和 AppSecret（所有者在公众号后台「设置与开发 → 基本配置」里取，在 ogn 后台「凭据」里填，不会自己过期；重置 Secret 才会换）。
没有登录态要保活：每轮用它们换 access_token（`cgi-bin/stable_token`，2 小时有效；稳定版接口，同一个号在有效期内重复调用给同一个令牌，
不会把别的进程的顶掉），令牌不存、不进日志和状态。调用方的出口 IP 要在公众号后台的「IP 白名单」里，不在名单里接口回 40164。
文章从两处取（所有者的号 2026-11-24 实测：`freepublish`（已发布）和草稿箱都是空的，27 篇图文都在素材库里）：
- `freepublish/batchget`：用「发布」能力发布的文章；
- `material/batchget_material`（type=news）：素材库里的图文（网页后台群发过的、存成素材的）。
两处都从头翻完（一次 10 条、带正文），一条里可能有好几篇（头条、次条），每篇存一行，source 记是哪一处来的；同一篇两处都有时（地址一样）只留已发布的那份。
正文（HTML）原样存着，整理成本站的样子是读的时候的事。没了的靠 last_seen_at 判断，不删行；翻页有一页没拿到就整轮作废，不拿半份列表判断谁没了。
"""

import hashlib
import http.client
import json
import time
import urllib.error
import urllib.request

import creds
from common import cfg, log, now, user_agent
from store import kv_set, set_status

JOB = "wechat"
API = "https://api.weixin.qq.com/cgi-bin/"
LIMIT = 16 << 20
PAUSE = 0.5
RETRY = 3600
PER_PAGE = 10
TRIES = 2
MAX_PAGES = 500
# 要所有者处理的错误：AppID 或 Secret 不对（40001、40013、40125）、出口 IP 不在白名单（40164、61004）、这个号没有这个接口的权限（48001）。
BAD_CREDS = {40001, 40013, 40125, 40243}
BAD_IP = {40164, 61004}
NO_PERMISSION = {48001, 50001}


class FetchError(Exception):
    pass


class AuthError(Exception):
    """要所有者处理的错误，message 就是告诉他做什么。"""


def every() -> int:
    return cfg(JOB, "every_seconds")


def call(path: str, body: dict | None = None, **query) -> dict:
    """调一个接口（POST JSON）。出错的回复里（errcode 不是 0）按错误码分类；错误信息里不带令牌。"""
    url = API + path
    if query:
        from urllib.parse import urlencode
        url += "?" + urlencode(query)
    data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
    raw = b""
    for attempt in range(TRIES):
        req = urllib.request.Request(url, data=data, headers={"User-Agent": user_agent(), "Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read(LIMIT + 1)
            break
        except urllib.error.HTTPError as e:
            raise FetchError(f"HTTP {e.code}：{path}")
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
            # 回复读到一半断了（IncompleteRead）之类的网络问题：再试一次，还不行才算失败。
            if attempt + 1 == TRIES:
                raise FetchError(f"连不上或回复不完整：{path}（{getattr(e, 'reason', None) or type(e).__name__}）")
            time.sleep(PAUSE)
    if len(raw) > LIMIT:
        raise FetchError(f"回得太大（超过 {LIMIT} 字节）：{path}")
    try:
        d = json.loads(raw)
    except ValueError as e:
        raise FetchError(f"不是 JSON：{path}（{e}）")
    if not isinstance(d, dict):
        raise FetchError(f"回的不是对象：{path}")
    code = d.get("errcode")
    if code:
        msg = str(d.get("errmsg") or "")
        if code in BAD_IP:
            raise AuthError(f"出口 IP 不在公众号的 IP 白名单里（{msg}）：要所有者在公众号后台「设置与开发 → 基本配置」的 IP 白名单里加上这个地址")
        if code in BAD_CREDS:
            raise AuthError(f"AppID 或 AppSecret 不对（{code}）：要所有者在公众号后台核对、在 ogn 后台「凭据」里重新填")
        if code in NO_PERMISSION:
            raise AuthError(f"这个公众号没有 {path} 接口的权限（{code}）：要所有者在公众号后台「设置与开发 → 接口权限」里看")
        raise FetchError(f"{path} 回错误 {code}：{msg}")
    return d


def access_token(appid: str, secret: str) -> str:
    d = call("stable_token", {"grant_type": "client_credential", "appid": appid, "secret": secret, "force_refresh": False})
    token = d.get("access_token")
    if not token:
        raise FetchError("换令牌的回复里没有 access_token")
    return token


def _flatten(it: dict, id_key: str, source: str) -> list[dict]:
    """一条发布（或一个素材）里的每一篇：news_item 加上它所在条目的号、第几篇、时间和来源。素材没有 create_time，用它的 update_time。"""
    content = it.get("content") or {}
    updated = content.get("update_time") or it.get("update_time") or 0
    return [{**news, "article_id": it.get(id_key), "idx": idx, "source": source, "create_time": content.get("create_time") or updated,
             "update_time": updated}
            for idx, news in enumerate(content.get("news_item") or []) if isinstance(news, dict)]


def fetch_materials(token: str) -> list[dict]:
    """素材库里的图文。"""
    out: list[dict] = []
    offset, total = 0, None
    for _ in range(MAX_PAGES):
        d = call("material/batchget_material", {"type": "news", "offset": offset, "count": PER_PAGE}, access_token=token)
        total = d.get("total_count", total)
        items = d.get("item") or []
        for it in items:
            out += _flatten(it, "media_id", "material")
        offset += len(items)
        if not items or (total is not None and offset >= total):
            return out
        time.sleep(PAUSE)
    raise FetchError(f"素材列表翻了 {MAX_PAGES} 页还没完")


def _norm_url(url: str) -> str:
    return url.split("#")[0].replace("https://", "http://")


def fetch_articles(token: str) -> list[dict]:
    """全部文章：已发布的加上素材库里的图文（同一篇两处都有只留已发布的），每篇是 news_item 加上条目的号、第几篇、来源和时间。"""
    published = fetch_published(token)
    seen = {_norm_url(a.get("url") or "") for a in published if a.get("url")}
    return published + [a for a in fetch_materials(token) if not a.get("url") or _norm_url(a["url"]) not in seen]


def fetch_published(token: str) -> list[dict]:
    """已发布的文章。"""
    out: list[dict] = []
    offset, total = 0, None
    for _ in range(MAX_PAGES):
        d = call("freepublish/batchget", {"offset": offset, "count": PER_PAGE, "no_content": 0}, access_token=token)
        total = d.get("total_count", total)
        items = d.get("item") or []
        for it in items:
            out += _flatten(it, "article_id", "publish")
        offset += len(items)
        if not items or (total is not None and offset >= total):
            return out
        time.sleep(PAUSE)
    raise FetchError(f"文章列表翻了 {MAX_PAGES} 页还没完")


def article_id(a: dict) -> str:
    """本站用的文章号：发布号（素材是素材号）加上它里面的第几篇，取哈希的前 12 位（号很长）。"""
    return hashlib.sha1(f"{a['article_id']}:{a['idx']}".encode()).hexdigest()[:12]


def save_articles(conn, articles: list[dict], seen_at: int) -> None:
    for a in articles:
        if not a.get("article_id"):
            continue
        raw = {k: v for k, v in a.items() if k != "content"}
        conn.execute(
            "INSERT INTO wechat_articles (id, article_id, idx, source, title, author, digest, content, content_source_url, thumb_url, url,"
            " is_deleted, created_at, updated_at, raw, first_seen_at, last_seen_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET source = excluded.source, title = excluded.title, author = excluded.author, digest = excluded.digest,"
            " content = excluded.content, content_source_url = excluded.content_source_url, thumb_url = excluded.thumb_url,"
            " url = excluded.url, is_deleted = excluded.is_deleted, created_at = excluded.created_at, updated_at = excluded.updated_at,"
            " raw = excluded.raw, last_seen_at = excluded.last_seen_at",
            (article_id(a), a["article_id"], a["idx"], a.get("source") or "publish", a.get("title") or "", a.get("author") or "", a.get("digest") or "",
             a.get("content") or "", a.get("content_source_url") or "", a.get("thumb_url") or "", a.get("url") or "",
             bool(a.get("is_deleted")), int(a.get("create_time") or 0), int(a.get("update_time") or 0),
             json.dumps(raw, ensure_ascii=False), seen_at, seen_at))
    conn.commit()


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"wechat: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    appid, secret = creds.get("WECHAT_APPID"), creds.get("WECHAT_APPSECRET")
    if not appid or not secret:
        _report(conn, "no_secret", "还没有公众号的 AppID 和 AppSecret：要所有者在公众号后台「设置与开发 → 基本配置」里取、在 ogn 后台「凭据」里填")
        return RETRY
    started = now()
    try:
        token = access_token(appid, secret)
        articles = fetch_articles(token)
    except AuthError as e:
        _report(conn, "auth_invalid", str(e))
        return RETRY
    except FetchError as e:
        _report(conn, "error", f"取文章列表失败：{e}")
        return RETRY
    save_articles(conn, articles, started)
    kv_set(conn, "wechat:last_full_list_at", started)
    pub = sum(1 for a in articles if a.get("source") == "publish")
    _report(conn, "ok", f"文章 {len(articles)} 篇（已发布 {pub}、素材库图文 {len(articles) - pub}）", articles=len(articles))
    return None
