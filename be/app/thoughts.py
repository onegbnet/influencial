"""思想栏的知乎摘录（所有者定的）：只放所有者在后台手动加的；每一条是某篇知乎回答原文里连续的一段，一字不差。
被选进思想的回答，动态栏不再放（前端按 /v1/thoughts/zhihu 给的回答号排除）。

「一字不差」在这里核：回答的全文（抓取进程存的 HTML）先转成纯文本——每个段落一行、段落内的空白并成一个空格——
再在里面找所有者粘贴来的那一段。空格和换行一律不算，有没有、有几个都行（从网页上复制常常多出或少了换行、空格，
原文里分了段的几句也常被连着写），别的字一个都不能差；找到了存的是原文里那一段（段落之间是换行），不是粘贴来的样子。
另一种是「全文选录」：整篇回答原样放进思想栏，只记回答号，文字每次按原文现取；只有整篇不超过 max_chars 个字的回答能这样选。
摘录存在站点库（kv 的 thoughts:zhihu），正式站、预览站各存各的，跟代表作品、视频配对一样。
"""

import re
from html.parser import HTMLParser

from common import cfg

KEY = "thoughts:zhihu"
# 一共最多几条，防手滑。
MAX_ITEMS = 300


def max_chars() -> int:
    """思想栏放的一条最多几个字：摘一段的按原文里那一段算，全文选录的按整篇算——整篇超过它的回答不能全文选录（所有者定的）。
    在 config.json 的 thoughts.max_chars，现读。"""
    return int(cfg("thoughts", "max_chars"))

# 这些标签的开头、结尾都算段落边界；<br> 也是。其余标签（加粗、链接、上标的引用号、公式）只取里面的字。
_BLOCKS = {
    "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt", "figcaption", "figure", "footer",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "ol", "p", "pre", "section", "table", "td", "th",
    "tr", "ul", "br",
}
_SKIP = {"script", "style", "noscript", "template"}
_WS = re.compile(r"\s+")
# 看不见的字（零宽空格之类）不算字，知乎的正文里偶尔夹着。
_INVISIBLE = re.compile("[​‌‍⁠﻿]")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paras: list[str] = []
        self._cur: list[str] = []
        self._skip = 0

    def _flush(self) -> None:
        s = _WS.sub(" ", _INVISIBLE.sub("", "".join(self._cur))).strip()
        if s:
            self.paras.append(s)
        self._cur = []

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self._skip += 1
        elif tag in _BLOCKS:
            self._flush()

    def handle_startendtag(self, tag, attrs):
        if tag in _BLOCKS:
            self._flush()

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCKS:
            self._flush()

    def handle_data(self, data):
        if not self._skip:
            self._cur.append(data)


def paragraphs(body_html: str) -> list[str]:
    """回答全文的纯文本，一段一个字符串（后台摘录页显示的原文就是这个）。"""
    p = _Text()
    p.feed(body_html or "")
    p.close()
    p._flush()
    return p.paras


def _text(body_html: str) -> str:
    """原文的纯文本：段落之间是换行，段落内只有单个空格。"""
    return "\n".join(paragraphs(body_html))


def _squeeze(s: str) -> tuple[str, list[int]]:
    """去掉全部空白和看不见的字，返回剩下的字，和每个字在 s 里的位置。"""
    chars, where = [], []
    for i, ch in enumerate(s):
        if not ch.isspace() and not _INVISIBLE.match(ch):
            chars.append(ch)
            where.append(i)
    return "".join(chars), where


def locate(body_html: str, excerpt: str) -> str | None:
    """在原文里找 excerpt：找到了返回原文里那一段（段落之间是换行），找不到返回 None。
    比较时两边的空白（空格、换行）一律去掉、看不见的字去掉，此外逐字相同才算。"""
    text = _text(body_html)
    needle, _ = _squeeze(excerpt or "")
    if not needle:
        return None
    flat, where = _squeeze(text)
    pos = flat.find(needle)
    if pos < 0:
        return None
    return text[where[pos]:where[pos + len(needle) - 1] + 1]


def full_text(body_html: str) -> str:
    """全文选录放的：整篇原文的纯文本，段落之间是换行（跟后台摘录页显示的原文一样）。"""
    return _text(body_html)


def verbatim(body_html: str, text: str) -> bool:
    """存着的摘录还原样在原文里（原文改过、这一段没了就是 False）。"""
    return bool(text) and text in _text(body_html)


def diverge(body_html: str, excerpt: str) -> str:
    """摘录在原文里找不到时，说清从哪个字开始对不上（后台的报错用；同样不算空白）。"""
    needle, _ = _squeeze(excerpt or "")
    if not needle:
        return "摘录是空的"
    flat, _ = _squeeze(_text(body_html))
    # 能在原文里找到的最长开头：开头越长越难找到，所以二分。
    lo, hi = 0, len(needle)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if needle[:mid] in flat:
            lo = mid
        else:
            hi = mid - 1
    if lo == 0:
        return f"第一个字「{needle[0]}」原文里就没有"
    at = flat.find(needle[:lo]) + lo
    return (f"前 {lo} 个字对得上（到「{needle[max(0, lo - 8):lo]}」），往下摘录是「{needle[lo:lo + 8]}」，"
            f"原文这里是「{flat[at:at + 8] or '（原文到头了）'}」")
