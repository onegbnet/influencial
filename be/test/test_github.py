"""用本机起的假 GitHub 接口测 github.run（翻页、只存公开的、额度用完、出错整轮作废、只给 pushed_at 变了的仓库取最新三笔提交），再测首页「兴趣」栏（/v1/home?section=interests：
只列后台勾选了的、还在的，最近推送的在前）和后台的勾选接口。不联网（数据库用 PG 测试库）。用法：python3 be/test/test_github.py"""

import json, os, re, sys, threading, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgtest import APP, Env

env = Env()
ok = env.ok
import common
common.CONFIG_FILE = env.data / "config.json"
config = json.load(open(APP / "config.example.json"))
config["github"]["org"] = ""


def write_config():
    json.dump(config, open(common.CONFIG_FILE, "w"))


write_config()
import api, github, store
github.PAUSE = 0
github.PER_PAGE = 2


def repo(i, name, pushed, **kw):
    return {"id": i, "name": name, "private": False, "description": kw.get("description"), "language": kw.get("language"),
            "homepage": kw.get("homepage"), "topics": kw.get("topics", []), "stargazers_count": kw.get("stars", 0), "fork": kw.get("fork", False),
            "archived": kw.get("archived", False), "size": kw.get("size", 100), "default_branch": "master", "created_at": "2012-12-09T14:06:23Z", "pushed_at": pushed}


REPOS = [
    repo(1, "myproject", "2026-06-22T12:57:47Z", description="Tiny Cloudflare Workers for daily use.", language="JavaScript", homepage="https://example.org"),
    repo(2, "logflare", "2026-05-23T17:36:29Z", description="A (b/v)log system.", stars=2),
    repo(3, "planflare", "2026-04-02T00:10:03Z", size=0),
    repo(4, "ccs", "2026-10-19T12:47:53Z", description="Common Components", language="JavaScript", topics=["components"]),
    repo(5, "forked", "2026-11-01T00:00:00Z", description="别人的", fork=True),
]
state = {"fail": None, "secret": False, "commits": None}
asked = []


class Fake(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        asked.append((u.path, q, self.headers.get("User-Agent"), self.headers.get("Accept")))
        if state["fail"] == "rate":
            self.send_response(403)
            self.send_header("x-ratelimit-remaining", "0")
            self.send_header("x-ratelimit-reset", str(common.now() + 600))
            self.end_headers()
            return
        if state["fail"] == "page2" and q.get("page") == ["2"]:
            self.send_response(502)
            self.end_headers()
            return
        m = re.fullmatch(r"/repos/exampleorg/([^/]+)/(commits|branches)", u.path)
        if m:
            name, what = m.groups()
            if state["commits"] == "rate":
                self.send_response(403)
                self.send_header("x-ratelimit-remaining", "0")
                self.send_header("x-ratelimit-reset", str(common.now() + 600))
                self.end_headers()
                return
            r = next((x for x in REPOS if x["name"] == name), None)
            if not r or state["commits"] == "gone":
                self.send_response(404)
                self.end_headers()
                return
            if r["size"] == 0:  # 空仓库
                self.send_response(409)
                self.end_headers()
                return
            if what == "branches":
                # myproject 另有一个 test 分支，列在默认分支前面
                body = json.dumps([{"name": n} for n in (["test", "master"] if name == "myproject" else ["master"])]).encode()
            else:
                n = int(q["per_page"][0])
                branch = q["sha"][0]
                if branch == "test":  # 比 master 新的一笔，加上跟 master 同一笔的一笔
                    items = [("myproject-test-0", "2026-12-06T08:58:42Z", "只在 test 上"), ("myproject-0", "2026-06-22T12:00:00Z", "第 0 笔")]
                else:
                    items = [(f"{name}-{k}", f"2026-06-{22 - k:02d}T12:00:00Z", f"第 {k} 笔") for k in range(n + 2)]
                body = json.dumps([{"sha": sha, "commit": {"message": f"{msg}\n\n详细说明", "author": {"date": "2020-01-01T00:00:00Z"}, "committer": {"date": d}}}
                                   for sha, d, msg in items[:n + 2]]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path != "/orgs/exampleorg/repos":
            self.send_response(404)
            self.end_headers()
            return
        per, page = int(q["per_page"][0]), int(q["page"][0])
        items = REPOS + ([{**repo(9, "secret", "2026-11-02T00:00:00Z"), "private": True}] if state["secret"] else [])
        body = json.dumps(items[(page - 1) * per:page * per]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=fake.serve_forever, daemon=True).start()
github.API = f"http://127.0.0.1:{fake.server_address[1]}/"
conn = store.connect(init=True)


def status():
    return store.job_statuses(conn)["github"]


ok(github._unix("2026-06-22T12:57:47Z") == 1782133067 and github._unix(None) == 0, "pushed_at (UTC) to unix seconds; none is 0")

# 没填组织：error，不调接口
r = github.run(conn)
ok(r == github.RETRY and status()["state"] == "error" and "github.org" in status()["message"] and not asked, "no org -> error")
config["github"]["org"] = "exampleorg"
write_config()

# 正常：翻到不满一页为止，只存公开的
state["secret"] = True
r = github.run(conn)
rows = {x["name"]: x for x in conn.execute("SELECT * FROM github_repos").fetchall()}
ok(r is None and status()["state"] == "ok" and status()["repos"] == 5 and set(rows) == {"myproject", "logflare", "planflare", "ccs", "forked"},
   f"all public repos saved, private one skipped: {status()}")
lists = [a for a in asked if a[0] == "/orgs/exampleorg/repos"]
ok([a[1]["page"] for a in lists] == [["1"], ["2"], ["3"], ["4"]] and all(a[1]["type"] == ["public"] for a in lists)
   and asked[0][2].startswith("influencial/") and asked[0][3] == "application/vnd.github+json", f"paged until a short page, public only: {asked}")
t = rows["myproject"]
ok(t["description"] == "Tiny Cloudflare Workers for daily use." and t["language"] == "JavaScript" and t["homepage"] == "https://example.org"
   and t["pushed_at"] == 1782133067 and rows["logflare"]["language"] == "" and rows["logflare"]["stars"] == 2 and rows["ccs"]["topics"] == ["components"],
   "fields; missing language/description stored as empty strings")
state["secret"] = False
# 最新三笔提交：先列分支、每个分支取三笔、合并去重取最新三笔，标分支（同一笔标默认分支）；空仓库（409）是空数组，私有的不取
cpaths = [(a[0].split("/")[3], a[0].split("/")[4], a[1].get("sha")) for a in asked if a[0].startswith("/repos/")]
ok([x for x in cpaths if x[1] == "branches"] == [(n, "branches", None) for n in ("forked", "ccs", "myproject", "logflare", "planflare")]
   and [x[2] for x in cpaths if x[0] == "myproject" and x[1] == "commits"] == [["master"], ["test"]]
   and all(a[1]["per_page"] in (["3"], ["20"]) for a in asked if a[0].startswith("/repos/")), f"branches then commits per branch, default branch first: {cpaths}")
rows = {x["name"]: x for x in conn.execute("SELECT * FROM github_repos").fetchall()}
ok(rows["myproject"]["commits"] == [{"sha": "myproject-test-0", "message": "只在 test 上", "date": github._unix("2026-12-06T08:58:42Z"), "branch": "test"},
                                  {"sha": "myproject-0", "message": "第 0 笔", "date": github._unix("2026-06-22T12:00:00Z"), "branch": "master"},
                                  {"sha": "myproject-1", "message": "第 1 笔", "date": github._unix("2026-06-21T12:00:00Z"), "branch": "master"}]
   and rows["myproject"]["commits_pushed_at"] == rows["myproject"]["pushed_at"] and rows["planflare"]["commits"] == [],
   f"newest three over all branches, first line only, same commit tagged with the default branch; empty repo -> []: {rows['myproject']['commits']}")
n_asked = len(asked)
conn.execute("UPDATE github_repos SET last_seen_at = last_seen_at - 10")
conn.commit()
ok(github.run(conn) is None and len([a for a in asked[n_asked:] if a[0].startswith("/repos/")]) == 0, "pushed_at unchanged -> commits not fetched again")
# 旧格式（没标分支）的提交要重取
conn.execute("UPDATE github_repos SET commits = '[{\"sha\": \"x\", \"message\": \"m\", \"date\": 1}]' WHERE name = 'logflare'")
conn.execute("UPDATE github_repos SET last_seen_at = last_seen_at - 10")
conn.commit()
n_asked = len(asked)
ok(github.run(conn) is None and {a[0].split("/")[3] for a in asked[n_asked:] if a[0].startswith("/repos/")} == {"logflare"}
   and conn.execute("SELECT commits->0->>'branch' AS b FROM github_repos WHERE name = 'logflare'").fetchone()["b"] == "master", "commits stored without a branch are fetched again")
next(x for x in REPOS if x["name"] == "ccs")["pushed_at"] = "2026-10-20T00:00:00Z"
conn.execute("UPDATE github_repos SET last_seen_at = last_seen_at - 10")
conn.commit()
n_asked = len(asked)
ok(github.run(conn) is None and {a[0].split("/")[3] for a in asked[n_asked:] if a[0].startswith("/repos/")} == {"ccs"}, "only the repo whose pushed_at changed is refetched")
# 一轮最多取 max_commit_fetches 个，剩下的下一轮；取不到的跳过、别的接着取；额度用完停下
conn.execute("UPDATE github_repos SET commits = NULL, commits_pushed_at = NULL")
conn.commit()
config["github"]["max_commit_fetches"] = 2
write_config()
n_asked = len(asked)
r = github.run(conn)
ok(r == 3600 and [a[0].split("/")[3] for a in asked[n_asked:] if a[0].endswith("/branches")] == ["forked", "ccs"]
   and "3 个的最新提交还没取到" in status()["message"], f"capped, newest push first, retry soon: {r} {status()['message']}")
state["commits"] = "gone"
config["github"]["max_commit_fetches"] = 40
write_config()
r = github.run(conn)
ok(r == 3600 and status()["state"] == "ok", "a repo whose commits can't be fetched is skipped, the round still ends ok")
state["commits"] = "rate"
r = github.run(conn)
ok(status()["state"] == "quota" and 600 <= r <= 700 and conn.execute("SELECT count(*) AS n FROM github_repos WHERE last_seen_at = (SELECT max(last_seen_at) FROM github_repos)").fetchone()["n"] == 5,
   f"commit quota used up -> quota, the list is still saved: {r}")
state["commits"] = None
ok(github.run(conn) is None and status()["state"] == "ok" and conn.execute("SELECT count(*) AS n FROM github_repos WHERE commits IS NULL").fetchone()["n"] == 0, "caught up")

# 额度用完：quota，等到 GitHub 说的恢复时间；出错整轮作废，库里的不动
state["fail"] = "rate"
r = github.run(conn)
ok(status()["state"] == "quota" and 600 <= r <= 700, f"rate limited -> quota, retry after reset: {r}")
state["fail"] = "page2"
before = store.kv_get(conn, "github:last_full_list_at")
r = github.run(conn)
ok(r == github.RETRY and status()["state"] == "error" and "HTTP 502" in status()["message"] and store.kv_get(conn, "github:last_full_list_at") == before,
   "a page failed -> error, the round is dropped")
config["github"]["org"] = "nobody"
write_config()
state["fail"] = None
r = github.run(conn)
ok(r == github.RETRY and "没有这个组织" in status()["message"], "unknown org -> error")
config["github"]["org"] = "exampleorg"
write_config()

# 接口：首页只列这个站点后台勾选了的（还没勾过就一个都没有），最近推送的在前；删了的不列
(env.data / "secrets").mkdir(exist_ok=True)
(env.data / "secrets" / "influencial.env").write_text("INFLUENCIAL_API_TOKEN=tok\nINFLUENCIAL_ADMIN_TOKEN=adm\n" + env.extra_schema("PROD_") + env.source_readonly())
srv = api.start(port=0)
base = f"http://127.0.0.1:{srv.server_address[1]}"


def get(path, token="tok"):
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"}), timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, None


def put(body, token="adm"):
    r = urllib.request.Request(base + "/v1/admin/github", data=json.dumps(body).encode(), method="PUT",
                               headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


import items
items.CACHE_SECONDS = 0
def listed():
    s_, b_ = get("/v1/home?section=interests")
    return s_, (b_["outputs"][0]["orderedItems"] if s_ == 200 else b_)
ok(listed() == (200, []), "nothing picked yet: nothing listed")
s, body = get("/v1/admin/github", token="adm")
ok(s == 200 and [(x["name"], x["shown"], x["fork"], x["empty"]) for x in body["items"]]
   == [("forked", False, True, False), ("ccs", False, False, False), ("myproject", False, False, False), ("logflare", False, False, False), ("planflare", False, False, True)],
   f"admin: every live public repo, newest push first, fork and empty marked: {body}")
ok(get("/v1/admin/github")[0] == 401 and put({"ids": [1]}, token="tok")[0] == 401, "read token can't touch the picks")
ok(put({"ids": [1, 99]}) == (400, {"error": "unknown_repo", "message": "没有这些仓库：99"}) and put({"ids": ["1"]})[1]["error"] == "bad_ids"
   and put({"ids": [True]})[1]["error"] == "bad_ids" and put({})[1]["error"] == "bad_ids", "only live repos; ids are numbers")
ok(put({"ids": [2, 1, 1, 5]}) == (200, {"ids": [1, 2, 5]}), "save picks, duplicates dropped")
s, body = listed()
ok(s == 200 and [x["name"] for x in body] == ["forked", "myproject", "logflare"], f"listed: picked ones, newest push first (a picked fork too): {body}")
ok(body[1] == {"id": "https://example.org/items/github.repo/1", "type": "Repository", "platform": "github.repo", "name": "myproject",
               "url": "/to/github/repo/myproject", "published": "2012-12-09T14:06:23Z", "updated": "2026-06-22T12:57:47Z",
               "attributedTo": {"type": "Organization", "name": "exampleorg", "url": "https://github.com/exampleorg", "platform": "github"}, "heat": 0,
               "recent": [{"type": "Commit", "hash": "myproject-test-0", "summary": "只在 test 上", "committed": "2026-12-06T08:58:42Z", "branch": "test"},
                          {"type": "Commit", "hash": "myproject-0", "summary": "第 0 笔", "committed": "2026-06-22T12:00:00Z", "branch": "master"},
                          {"type": "Commit", "hash": "myproject-1", "summary": "第 1 笔", "committed": "2026-06-21T12:00:00Z", "branch": "master"}],
               "summary": "Tiny Cloudflare Workers for daily use."}, f"item: {body[1]}")
ok([x["shown"] for x in get("/v1/admin/github", token="adm")[1]["items"]] == [True, False, True, True, False], "admin list shows the picks")
ok(get("/v1/home?section=interests", token="nope")[0] == 401, "read token required")
REPOS[:] = [x for x in REPOS if x["name"] != "logflare"]
# 上一轮当作是早些时候跑的（同一秒里跑两轮分不出谁没了）。
conn.execute("UPDATE github_repos SET last_seen_at = last_seen_at - 10")
conn.commit()
ok(github.run(conn) is None and [x["name"] for x in listed()[1]] == ["forked", "myproject"]
   and "logflare" not in [x["name"] for x in get("/v1/admin/github", token="adm")[1]["items"]], "a repo gone from the list is no longer listed")
s, body = get("/v1/status")
ok(s == 200 and body["github"] == {"repos": 4, "shown": 2}, f"status counts: {body and body['github']}")
ok(put({"ids": []}) == (200, {"ids": []}) and listed() == (200, []), "empty list unpicks all")

srv.shutdown()
fake.shutdown()
conn.close()
env.finish()
