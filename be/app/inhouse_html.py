"""所有者自己的两个编辑后台（WordPress、MediaWiki）的正文 HTML，在网站上显示之前的整理（接口进程用，见 inhouse_api.py）。

两个后台前面有门禁、公众进不去，旧站也关了，所以正文里指向它们的链接和图都要换成本站的地址：
- 文章 → /{站点}/{文章号}，维基条目 → /wiki/{标题}，Flickr 的照片 → /photo/{号}（旧站的照片页跟本站一样按 Flickr 的号）；
- 图 → 本站的图片代理：WordPress 上传的 /img/wp/…，维基的文件 /img/mw/…，Flickr 的 /image/{号}/{尺寸}；
- 认得出是自己的、但本站没有的（没发布的文章、删了的条目、旧站别的页面、旧子域名），链接去掉、文字留着，图去掉——指过去也打不开；
- 维基：红链（指向还没写的条目）去掉链接留文字；图外面那层指向文件页的链接去掉（本站不做文件页，所有者 2026-11-07 定的）；
  文件不存在的图（解析结果里标了 mw:Error）整个去掉。
站外的链接原样留着，加 rel="nofollow noopener"。另外去掉本站用不上也不该有的东西：脚本、样式表、内嵌框架、表单的外壳、
事件属性、注释，以及正文自带的颜色、背景和字体（本站是纯黑白灰，层次靠字重和间距），缩进、对齐这些排版留着。
"""

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, unquote, urlsplit

from common import cfg

# 自己的主机：以前放过同一批内容的旧域名和它们的子域名（config.json 的 instance.old_domains），和两个编辑后台现在的主机名
# （wordpress.host、mediawiki.host）。正文里指向这些的链接和图要换成本站的地址；相对地址（/photo/…、/wiki/…、/images/…）跟它们一样认。
# 旧站按子域名分的博客（子域名 → 站点路径）在 instance.old_subdomain_sites。
UPLOADS = "/wp-content/uploads/"
# Flickr 图床文件名的后缀 → 本站裸图 /image/{号}/{尺寸} 的尺寸（跟 Flickr「全部尺寸」页的字母不一样，见前端 lib/media.ts）。没有后缀的是 m。
FLICKR_SUFFIX = {"s": "sq", "q": "q", "t": "t", "m": "s", "n": "n", "w": "w", "": "m", "z": "z", "c": "c", "b": "l", "h": "h", "k": "k"}
# 旧站自己的 Flickr 镜像是 farm{n}.{instance.old_flickr_mirror}。
FARM_LABEL = re.compile(r"^farm\d+$")
FARM_FILE = re.compile(r"^/\d+/(\d+)_[0-9a-f]+(?:_([a-z]))?\.(?:jpe?g|png|gif)$")
FLICKR_IMAGE = re.compile(r"^/photo/image/(\d+)(?:/[a-z]+)?/?$")
FLICKR_PAGE = re.compile(r"^/(?:photo|photopage|photos/id)/(\d+)/?$")
# 维基的缩略图：/images/thumb/{h}/{hh}/{文件名}/{宽}px-{文件名}（SVG 之类的缩略图是 .png）。
MW_THUMB = re.compile(r"^thumb/([0-9a-f]/[0-9a-f]{2}/[^/]+)/[^/]+$")
# 维基里除了正文以外的名字空间的前缀：链过去的不是条目，本站没有那种页面。本站的名字（「文件」「分类」……）从维基的站点信息来，
# 这里是英文的规范名，各语言的维基都认。
MW_NAMESPACES = {"media", "special", "talk", "user", "user talk", "project", "project talk", "file", "image", "file talk", "mediawiki",
                 "mediawiki talk", "template", "template talk", "help", "help talk", "category", "category talk"}

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
# 连里面的内容一起去掉的。
DROP = {"script", "style", "iframe", "frame", "frameset", "object", "embed", "applet", "noscript", "template", "select", "textarea",
        "button", "input", "link", "meta", "base", "svg", "math"}
# 只去掉标签本身、里面的内容留着的。
UNWRAP = {"font", "form", "html", "head", "body", "center"}
ATTRS = {"class", "id", "title", "lang", "dir", "colspan", "rowspan", "scope", "headers", "start", "reversed", "type", "cite",
         "datetime", "alt", "width", "height", "name", "align", "valign", "abbr", "span", "style"}
# 内联样式里去掉的：颜色、背景、字体。
STYLE_DROP = re.compile(r"^(?:color|background(?:-[a-z]+)?|font(?:-family)?)$")
SRCSET_SPLIT = re.compile(r",\s+")


@dataclass
class Lookup:
    """整理正文要查的：本站有哪些文章、条目、图。都是还在的（没撤回、没删的）。"""
    # WordPress：站点路径；本站有的文章 (站点, 文章号)（后台勾选了的）；文章号 → 有这个号的站点（全部文章，多站点各站的号可能重）。
    sites: set = field(default_factory=set)
    posts: set = field(default_factory=set)
    post_sites: dict = field(default_factory=dict)
    # 上传的文件在 /wp-content/uploads/ 后面那一段（解码后的），原图和各档缩略图都在。
    uploads: set = field(default_factory=set)
    # 维基：条目标题（规范化后的）→ 标题本身；文件在 /images/ 后面那一段（解码后的）；正文以外的名字空间的前缀（小写）。
    wiki: dict = field(default_factory=dict)
    wiki_files: set = field(default_factory=set)
    namespaces: set = field(default_factory=lambda: set(MW_NAMESPACES))
    # Flickr 的照片号。
    flickr: set = field(default_factory=set)


def wiki_norm(title: str) -> str:
    """维基标题的规范写法：下划线当空格、连续空白并成一个、首字母大写（维基默认这样）。"""
    t = re.sub(r"\s+", " ", title.replace("_", " ")).strip()
    return t[:1].upper() + t[1:]


# 本站地址里不转义的字符：路径里本来就合法的（RFC 3986 的 sub-delims 和 : @）。前端（Astro）匹配路由前先 decodeURI，
# 解码后还剩 %2B 这种 decodeURI 不解的编码、而别的字符又解码过，就当成多重编码回 404——所以 C++示例 的 + 不能写成 %2B。
PATH_SAFE = "/:@!$&'()*+,;=~"


def wiki_path(title: str) -> str:
    """本站条目页的地址：/wiki/ 后面是标题，空格写成下划线（跟维基一样）。"""
    return "/wiki/" + quote(title.replace(" ", "_"), safe=PATH_SAFE)


def _farm(host: str) -> bool:
    label, _, domain = host.partition(".")
    return bool(FARM_LABEL.match(label)) and domain == cfg("instance", "old_flickr_mirror")


def _own(host: str) -> bool:
    if host in (cfg("wordpress", "host"), cfg("mediawiki", "host")):
        return True
    return any(host == d or host.endswith("." + d) for d in cfg("instance", "old_domains"))


class _Target:
    """一个地址整理成什么：kind 是 internal（本站地址）、external（站外，原样）、drop（本站没有，去掉）。"""
    __slots__ = ("kind", "url")

    def __init__(self, kind: str, url: str = ""):
        self.kind, self.url = kind, url


DROPPED = _Target("drop")


class Resolver:
    """按 Lookup 把正文里的一个地址换成本站的。"""

    def __init__(self, lookup: Lookup):
        self.lk = lookup

    def resolve(self, url: str, image: bool = False) -> _Target:
        u = (url or "").strip()
        if not u:
            return DROPPED
        if u.startswith("#"):
            return DROPPED if image else _Target("internal", u)
        try:
            parts = urlsplit(u)
            host = (parts.hostname or "").lower()
        except ValueError:
            return DROPPED
        scheme = parts.scheme.lower()
        if scheme and scheme not in ("http", "https"):
            # mailto 留着；javascript: 这类一律去掉。
            return _Target("external", u) if scheme == "mailto" and not image else DROPPED
        if host:
            if not _own(host):
                # 站外的图浏览器也不让显示（本站的 CSP 只放行本站的图），去掉。
                return DROPPED if image else _Target("external", u)
        elif not parts.path.startswith("/"):
            # 不带斜杠的相对地址：旧站上的写法，不知道相对于哪一页，也打不开。
            return DROPPED
        found = self._own(host, parts, image)
        return _Target("internal", found) if found else DROPPED

    def _own(self, host: str, parts, image: bool) -> str | None:
        lk = self.lk
        path = unquote(parts.path)
        frag = "#" + parts.fragment if parts.fragment and not image else ""
        at = path.find(UPLOADS)
        if at >= 0:
            rest = path[at + len(UPLOADS):]
            return "/img/wp/" + quote(rest, safe=PATH_SAFE) if rest in lk.uploads else None
        if path.startswith("/images/"):
            rest = path[len("/images/"):]
            m = MW_THUMB.match(rest)
            if (m.group(1) if m else rest) in lk.wiki_files:
                return "/img/mw/" + quote(rest, safe=PATH_SAFE)
            return None
        if _farm(host):
            m = FARM_FILE.match(path)
            if not m or m.group(1) not in lk.flickr:
                return None
            if image:
                return f"/image/{m.group(1)}/{FLICKR_SUFFIX.get(m.group(2) or '', 'm')}"
            return f"/photo/{m.group(1)}"
        m = FLICKR_IMAGE.match(path)
        if m:
            return f"/image/{m.group(1)}" if m.group(1) in lk.flickr else None
        if image:
            return None
        m = FLICKR_PAGE.match(path) or (re.match(r"^/id/(\d+)/?$", path) if host.startswith("photostream.") else None)
        if m:
            return f"/photo/{m.group(1)}" if m.group(1) in lk.flickr else None
        title = None
        if path.startswith("/wiki/"):
            title = path[len("/wiki/"):]
        elif path == "/index.php" and (host in ("", cfg("mediawiki", "host"))):
            q = parse_qs(parts.query)
            if "title" in q and not ({"redlink", "action", "oldid", "diff"} & set(q)):
                title = q["title"][-1]
        if title is not None:
            return self._wiki(title, frag)
        return self._post(host, path, parts.query)

    def _wiki(self, title: str, frag: str) -> str | None:
        t = wiki_norm(title)
        if ":" in t and t.split(":", 1)[0].strip().lower() in self.lk.namespaces:
            return None
        found = self.lk.wiki.get(t)
        return wiki_path(found) + frag if found else None

    def _post(self, host: str, path: str, query: str) -> str | None:
        lk = self.lk
        segs = [s for s in path.split("/") if s]
        p = parse_qs(query).get("p", [""])[-1]
        pid = p if p.isdigit() else next((s for s in reversed(segs) if s.isdigit()), "")
        if not pid:
            return None
        pid = int(pid)
        site = None
        label = host.split(".")[0] if host.count(".") >= 2 else ""
        if label in cfg("instance", "old_subdomain_sites"):
            site = cfg("instance", "old_subdomain_sites")[label]
        else:
            rest = segs[1:] if segs[:1] == ["blog"] else segs
            if rest and rest[0] in lk.sites:
                site = rest[0]
        if site:
            return f"/{site}/{pid}" if (site, pid) in lk.posts else None
        # 地址里看不出是哪个站点（旧站的 ?p=…、按分类的旧地址），这个号只在一个站点上有才算。
        sites = lk.post_sites.get(pid) or set()
        if len(sites) != 1:
            return None
        site = next(iter(sites))
        return f"/{site}/{pid}" if (site, pid) in lk.posts else None


def _attr(name: str, value: str | None) -> str:
    return f" {name}" if value is None else f' {name}="{html.escape(value, quote=True)}"'


def _style(value: str) -> str:
    keep = []
    for decl in value.split(";"):
        prop, _, val = decl.partition(":")
        prop, val = prop.strip().lower(), val.strip()
        if not prop or not val or STYLE_DROP.match(prop) or re.search(r"url\(|expression|@import", val, re.I):
            continue
        keep.append(f"{prop}: {val}")
    return "; ".join(keep)


HEADING = re.compile(r"^h([1-6])$")


class _Rewriter(HTMLParser):
    def __init__(self, resolver: Resolver, heading_shift: int = 0):
        super().__init__(convert_charrefs=False)
        self.r = resolver
        self.shift = heading_shift
        self.out: list[str] = []
        # 正在去掉的元素（连内容）：标签名和嵌套深度。
        self.dropping: str | None = None
        self.drop_depth = 0
        # 每个打开的 <a>：留着没有（去掉的那些，结束标签也不写）。
        self.anchors: list[bool] = []

    def _start_drop(self, tag: str) -> None:
        if tag not in VOID:
            self.dropping, self.drop_depth = tag, 1

    def handle_starttag(self, tag, attrs):
        self._start(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._start(tag, attrs, True)

    def _start(self, tag: str, attrs: list, closed: bool) -> None:
        if self.dropping:
            if tag == self.dropping and not closed:
                self.drop_depth += 1
            return
        a = {k.lower(): v for k, v in attrs}
        if tag in DROP or "mw:Error" in (a.get("typeof") or ""):
            if not closed:
                self._start_drop(tag)
            return
        if tag in UNWRAP:
            return
        cls = a.get("class") or ""
        if tag == "a":
            self._anchor(a, cls, closed)
            return
        out = [f"<{self._tag(tag)}"]
        if tag == "img":
            src = self.r.resolve(a.get("src") or "", image=True)
            if src.kind != "internal":
                return
            out.append(_attr("src", src.url))
            if a.get("srcset"):
                cands = []
                for c in SRCSET_SPLIT.split(a["srcset"].strip()):
                    u, _, desc = c.strip().partition(" ")
                    t = self.r.resolve(u, image=True)
                    if t.kind == "internal":
                        cands.append(f"{t.url} {desc.strip()}".strip())
                if cands:
                    out.append(_attr("srcset", ", ".join(cands)))
            a = {k: v for k, v in a.items() if k not in ("src", "srcset", "loading", "decoding")}
            a.update({"loading": "lazy", "decoding": "async"})
        for k, v in a.items():
            if k in ATTRS or (tag == "img" and k in ("loading", "decoding", "sizes")):
                if k == "style":
                    v = _style(v or "")
                    if not v:
                        continue
                out.append(_attr(k, v))
        out.append(">")
        self.out.append("".join(out))

    def _anchor(self, a: dict, cls: str, closed: bool) -> None:
        classes = set(cls.split())
        href = a.get("href")
        if href is None:
            # 只是锚点（<a name>、<a id>），留着。
            t = None
        elif "new" in classes or "mw-file-description" in classes or "image" in classes:
            t = DROPPED
        else:
            t = self.r.resolve(href)
        if t is not None and t.kind == "drop":
            if not closed:
                self.anchors.append(False)
            return
        out = ["<a"]
        if t is not None:
            out.append(_attr("href", t.url))
        for k in ("id", "name", "title", "class"):
            if a.get(k):
                out.append(_attr(k, a[k]))
        if t is not None and t.kind == "external":
            if a.get("target"):
                out.append(_attr("target", a["target"]))
            out.append(_attr("rel", "nofollow noopener"))
        out.append("/>" if closed else ">")
        self.out.append("".join(out))
        if not closed:
            self.anchors.append(True)

    def handle_endtag(self, tag):
        if self.dropping:
            if tag == self.dropping:
                self.drop_depth -= 1
                if self.drop_depth == 0:
                    self.dropping = None
            return
        if tag in DROP or tag in UNWRAP or tag in VOID:
            return
        if tag == "a":
            if self.anchors and self.anchors.pop():
                self.out.append("</a>")
            return
        self.out.append(f"</{self._tag(tag)}>")

    def _tag(self, tag: str) -> str:
        m = HEADING.match(tag)
        return f"h{min(6, int(m.group(1)) + self.shift)}" if m and self.shift else tag

    def handle_data(self, data):
        if not self.dropping:
            # 文字里不会有能被当成标签的 <（那样的已经按标签解析掉了），& 后面不是实体的原样留着也没事；保险起见 < 和 > 再转义一次。
            self.out.append(data.replace("<", "&lt;").replace(">", "&gt;"))

    def handle_entityref(self, name):
        if not self.dropping:
            self.out.append(f"&{name};")

    def handle_charref(self, name):
        if not self.dropping:
            self.out.append(f"&#{name};")

    def handle_comment(self, data):
        pass

    def handle_decl(self, decl):
        pass

    def handle_pi(self, data):
        pass

    def unknown_decl(self, data):
        pass


def clean(content: str, lookup: Lookup) -> str:
    """整理一篇正文（WordPress 的文章、维基的条目都用它）。本站页面的标题是 <h1>，正文里的标题整篇往下挪，最高的一级变成 <h2>。"""
    levels = [int(x) for x in re.findall(r"<h([1-6])[\s>]", content or "", re.I)]
    w = _Rewriter(Resolver(lookup), max(0, 2 - min(levels)) if levels else 0)
    w.feed(content or "")
    w.close()
    # 没关上的 <a> 补上结束标签，免得把后面的页面都吞进链接里。
    w.out += ["</a>"] * sum(1 for kept in w.anchors if kept)
    return "".join(w.out).strip()


def text(fragment: str) -> str:
    """一小段 HTML（标题这类）的纯文本。"""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", "", fragment or ""))).strip()


class _Paragraphs(HTMLParser):
    """收正文的段落文字（<p>、<li>），图注、表格、代码、脚注、目录不算。"""
    SKIP = {"figure", "figcaption", "table", "pre", "sup", "script", "style", "noscript", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.depth = 0
        self.cur: list[str] | None = None
        self.paras: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in ("p", "li") and self.cur is None:
            self.cur, self.depth = [], 1
        elif tag in ("p", "li"):
            self.depth += 1
        elif tag == "br" and self.cur is not None:
            self.cur.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in ("p", "li") and self.cur is not None:
            self.depth -= 1
            if self.depth == 0:
                t = re.sub(r"\s+", " ", "".join(self.cur)).strip()
                if t:
                    self.paras.append(t)
                self.cur = None

    def handle_data(self, data):
        if self.cur is not None and not self.skip:
            self.cur.append(data)


# 维基条目开头的「论语 > 述而篇」这种面包屑：几个短词用 > 连起来。
BREADCRUMB = re.compile(r"^[^>]{1,40}(?:\s*>\s*[^>]{1,40})+$")


def excerpt(content: str, limit: int = 200) -> str:
    """卡片上的摘要：正文开头几段的文字，最多 limit 个字（卡片按行数截断，这里只管别太长）。"""
    p = _Paragraphs()
    p.feed(content or "")
    p.close()
    paras = [x for x in p.paras if not BREADCRUMB.match(x)] or ([text(content)] if not p.paras else [])
    out = ""
    for x in paras:
        out = f"{out} {x}" if out else x
        if len(out) >= limit:
            break
    return out[:limit].strip()
