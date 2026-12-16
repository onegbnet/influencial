"""GitHub：所有者的组织（config.json 的 github.org）的公开仓库，首页「兴趣」栏列它们（所有者 2026-11-26 要的）。

用 GitHub 的 REST 接口 `GET /orgs/{org}/repos?type=public`：公开仓库不用登录、不用令牌，没有登录态要保活。
不带令牌时每个出口 IP 每小时 60 次，一轮只用一两次（一页 100 个）；额度用完（403 或 429，x-ratelimit-remaining 是 0）
就等到 x-ratelimit-reset 再来。每个仓库存一行，号是 GitHub 的仓库号（改了名号不变）；没了的（删了、改成私有）靠 last_seen_at 判断，
不删行；翻页有一页没拿到就整轮作废，不拿半份列表判断谁没了。
首页卡片上还要列每个仓库最新的三笔更新（所有者 2026-12-06 要的，取所有分支里最新的、并标出在哪个分支）：先列分支（`GET /repos/{org}/{name}/branches`，最多 MAX_BRANCHES 个），
再每个分支取最新三笔提交（`commits?sha=<分支>`），合并、按提交时间取最新三笔；同一笔在好几个分支上的，标默认分支，没有就标先遇到的那个。
只取 pushed_at 跟上次取的时候不一样的仓库（pushed_at 记的是任何分支的推送，正好对得上），最近推送的先取；一轮最多取 config.json 的 github.max_commit_fetches 个仓库，
剩下的下一轮接着取，额度用完就停在那儿（列表已经存了）。
"""

import calendar
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from common import cfg, log, now, user_agent
from store import kv_set, set_status

JOB = "github"
API = "https://api.github.com/"
LIMIT = 8 << 20
PAUSE = 0.5
RETRY = 3600
PER_PAGE = 100
COMMITS = 3
MAX_BRANCHES = 20
MAX_PAGES = 50


class FetchError(Exception):
    pass


class RateLimited(Exception):
    """额度用完了；retry_at 是 GitHub 说的恢复时间（Unix 秒），说不出来就是 0。"""

    def __init__(self, retry_at: int):
        super().__init__(retry_at)
        self.retry_at = retry_at


def every() -> int:
    return cfg(JOB, "every_seconds")


def _get(path: str, **params) -> list | dict:
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": user_agent()})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read(LIMIT + 1)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429) and e.headers.get("x-ratelimit-remaining") == "0":
            try:
                raise RateLimited(int(e.headers.get("x-ratelimit-reset") or 0))
            except ValueError:
                raise RateLimited(0)
        if e.code == 404:
            raise FetchError(f"没有这个组织：{path}")
        raise FetchError(f"HTTP {e.code}：{path}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"连不上：{path}（{getattr(e, 'reason', None) or e}）")
    if len(data) > LIMIT:
        raise FetchError(f"超过 {LIMIT} 字节：{path}")
    try:
        return json.loads(data)
    except ValueError as e:
        raise FetchError(f"不是 JSON：{path}（{e}）")


def _unix(iso: str | None) -> int:
    """接口给的是 UTC 的 2024-03-19T12:34:56Z；没有（空仓库没推送过）是 0。"""
    try:
        return calendar.timegm(time.strptime((iso or "")[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def parse_commit(c: dict, branch: str) -> dict:
    """一笔提交：sha、说明的第一行（最多 200 字）、提交时间（Unix 秒）、所在的分支。"""
    commit = c["commit"]
    msg = str(commit.get("message") or "").strip().split("\n", 1)[0].strip()
    when = (commit.get("committer") or {}).get("date") or (commit.get("author") or {}).get("date")
    return {"sha": str(c["sha"]), "message": msg[:200], "date": _unix(when), "branch": branch}


def _repo_path(org: str, name: str) -> str:
    return f"repos/{urllib.parse.quote(org, safe='')}/{urllib.parse.quote(name, safe='')}"


def fetch_commits(org: str, name: str, default_branch: str, count: int = COMMITS) -> list[dict]:
    """所有分支里最新的 count 笔提交（新的在前）。空仓库（409）是空数组。"""
    path = _repo_path(org, name)
    try:
        bs = _get(path + "/branches", per_page=MAX_BRANCHES)
    except FetchError as e:
        if "HTTP 409" in str(e):
            return []
        raise
    if not isinstance(bs, list):
        raise FetchError(f"分支列表不是数组：{path}")
    names = [str(b["name"]) for b in bs if isinstance(b, dict) and b.get("name")]
    # 默认分支排第一：同一笔在好几个分支上时标它。
    names.sort(key=lambda n: n != default_branch)
    seen: dict[str, dict] = {}
    for i, branch in enumerate(names):
        if i:
            time.sleep(PAUSE)
        d = _get(path + "/commits", sha=branch, per_page=count)
        if not isinstance(d, list):
            raise FetchError(f"提交列表不是数组：{path}")
        try:
            for c in d:
                if isinstance(c, dict) and c["sha"] not in seen:
                    seen[c["sha"]] = parse_commit(c, branch)
        except (KeyError, TypeError, AttributeError) as e:
            raise FetchError(f"提交列表认不出来：{e!r}")
    return sorted(seen.values(), key=lambda c: -c["date"])[:count]


def parse_repo(r: dict) -> dict:
    return {
        "id": int(r["id"]), "name": str(r["name"]), "description": r.get("description") or "", "language": r.get("language") or "",
        "homepage": r.get("homepage") or "", "topics": [str(t) for t in r.get("topics") or []],
        "stars": int(r.get("stargazers_count") or 0), "fork": bool(r.get("fork")), "archived": bool(r.get("archived")),
        "size": int(r.get("size") or 0), "created_at": _unix(r.get("created_at")), "pushed_at": _unix(r.get("pushed_at")), "raw": r,
    }


def fetch_repos(org: str) -> list[dict]:
    out: list[dict] = []
    path = f"orgs/{urllib.parse.quote(org, safe='')}/repos"
    for page in range(1, MAX_PAGES + 1):
        d = _get(path, type="public", per_page=PER_PAGE, page=page)
        if not isinstance(d, list):
            raise FetchError(f"仓库列表不是数组：{path}")
        try:
            # 只要公开的：type=public 已经只给公开的，这里再挡一道。
            out += [parse_repo(r) for r in d if isinstance(r, dict) and not r.get("private")]
        except (KeyError, TypeError, ValueError) as e:
            raise FetchError(f"仓库列表认不出来：{e!r}")
        if len(d) < PER_PAGE:
            return out
        time.sleep(PAUSE)
    raise FetchError(f"仓库列表翻了 {MAX_PAGES} 页还没完")


def save_repos(conn, repos: list[dict], seen_at: int) -> None:
    for r in repos:
        conn.execute(
            "INSERT INTO github_repos (id, name, description, language, homepage, topics, stars, fork, archived, size, created_at, pushed_at,"
            " raw, first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET name = excluded.name, description = excluded.description, language = excluded.language,"
            " homepage = excluded.homepage, topics = excluded.topics, stars = excluded.stars, fork = excluded.fork, archived = excluded.archived,"
            " size = excluded.size, created_at = excluded.created_at, pushed_at = excluded.pushed_at, raw = excluded.raw,"
            " last_seen_at = excluded.last_seen_at",
            (r["id"], r["name"], r["description"], r["language"], r["homepage"], json.dumps(r["topics"], ensure_ascii=False), r["stars"],
             r["fork"], r["archived"], r["size"], r["created_at"], r["pushed_at"], json.dumps(r["raw"], ensure_ascii=False), seen_at, seen_at),
        )
    conn.commit()


# 要（重）取提交的仓库：没取过、取的时候的 pushed_at 不是现在的，或者存的是还没标分支的旧格式。
STALE = ("(commits_pushed_at IS DISTINCT FROM pushed_at OR (jsonb_array_length(commits) > 0 AND NOT (commits->0) ? 'branch'))")


def refresh_commits(conn, org: str) -> None:
    """给 pushed_at 变了（或没取过）的仓库取最新三笔提交；一个取不到（FetchError）跳过它、别的接着取，额度用完（RateLimited）往上抛。"""
    limit = int(cfg(JOB, "max_commit_fetches") or 0)
    rows = conn.execute(
        "SELECT id, name, pushed_at, raw->>'default_branch' AS default_branch FROM github_repos"
        " WHERE last_seen_at = (SELECT max(last_seen_at) FROM github_repos) AND pushed_at > 0 AND " + STALE + " ORDER BY pushed_at DESC, name LIMIT %s", (limit,)).fetchall()
    for i, r in enumerate(rows):
        if i:
            time.sleep(PAUSE)
        try:
            commits = fetch_commits(org, r["name"], r["default_branch"] or "")
        except FetchError as e:
            log(f"github: 取 {r['name']} 的提交失败：{e}")
            continue
        conn.execute("UPDATE github_repos SET commits = %s, commits_pushed_at = %s WHERE id = %s",
                     (json.dumps(commits, ensure_ascii=False), r["pushed_at"], r["id"]))
        conn.commit()


_last_state = None


def _report(conn, state: str, message: str, **extra) -> None:
    global _last_state
    set_status(conn, JOB, state, message, **extra)
    if (state, message) != _last_state:
        log(f"github: [{state}] {message}")
        _last_state = (state, message)


def run(conn) -> int | None:
    org = str(cfg(JOB, "org") or "").strip()
    if not org:
        _report(conn, "error", "还不知道取哪个组织的仓库：填 config.json 的 github.org")
        return RETRY
    started = now()
    try:
        repos = fetch_repos(org)
    except RateLimited as e:
        _report(conn, "quota", "GitHub 不带令牌的额度（每小时 60 次）用完了，等它恢复再取")
        return max(60, e.retry_at - now() + 60) if e.retry_at else RETRY
    except FetchError as e:
        _report(conn, "error", f"取仓库列表失败：{e}")
        return RETRY
    save_repos(conn, repos, started)
    kv_set(conn, "github:last_full_list_at", started)
    try:
        refresh_commits(conn, org)
    except RateLimited as e:
        _report(conn, "quota", "GitHub 不带令牌的额度（每小时 60 次）用完了，仓库列表已存，最新提交等它恢复再取")
        return max(60, e.retry_at - now() + 60) if e.retry_at else RETRY
    pending = conn.execute("SELECT count(*) AS n FROM github_repos WHERE last_seen_at = %s AND pushed_at > 0 AND " + STALE,
                           (started,)).fetchone()["n"]
    _report(conn, "ok", f"{org} 的公开仓库 {len(repos)} 个" + (f"，{pending} 个的最新提交还没取到" if pending else ""), repos=len(repos))
    return 3600 if pending else None
