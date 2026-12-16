"""所有者自己的两个编辑后台（WordPress、MediaWiki）在内网的取数：抓取任务 wordpress.py、mediawiki.py 取接口，
接口进程（inhouse_api.py）取正文里的图。

两个后台由运维管理，对外的域名（config.json 的 wordpress.host、mediawiki.host）前面有门禁、公众进不去；这里不走那条路，
在站点的 boxnet 上按容器名直连（config.json 里各自的 base），请求头带上对外的主机名（host）和 X-Forwarded-Proto: https，
程序就当成是从正门进来的 https 请求。不登录，所以读到的只有公开的内容（WordPress 只给已发布的）。
不跟跳转：被跳走多半是跳去了对外的域名，那边是门禁的登录页，不是要的数据。
"""

import json
import urllib.error
import urllib.parse
import urllib.request

from common import cfg, user_agent

LIMIT = 16 << 20
TIMEOUT = 60


class FetchError(Exception):
    """取不到。status 是 HTTP 状态码，网络层面的错误是 None。"""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def configured(section: str) -> bool:
    """config.json 里这个后台的内网地址填了没有；空着就是还没接上，任务不跑。"""
    return bool(cfg(section, "base"))


def get(section: str, path: str, params: dict | None = None, accept: str = "application/json") -> tuple[bytes, dict]:
    """GET 一个地址，返回响应体和响应头（键一律小写）。section 是 config.json 里的那一节（wordpress / mediawiki）。"""
    url = str(cfg(section, "base")).rstrip("/") + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={
        "Host": str(cfg(section, "host")), "X-Forwarded-Proto": "https", "Accept": accept, "User-Agent": user_agent(),
    })
    try:
        with _opener.open(req, timeout=TIMEOUT) as resp:
            data = resp.read(LIMIT + 1)
            headers = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            raise FetchError(f"HTTP {e.code}，被跳转到 {e.headers.get('Location')}：{path}", e.code)
        raise FetchError(f"HTTP {e.code}：{path}", e.code)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"连不上：{path}（{e}）")
    if len(data) > LIMIT:
        raise FetchError(f"超过 {LIMIT} 字节：{path}")
    return data, headers


def get_json(section: str, path: str, params: dict | None = None) -> tuple[object, dict]:
    data, headers = get(section, path, params)
    try:
        return json.loads(data), headers
    except ValueError as e:
        raise FetchError(f"不是 JSON：{path}（{e}）")
