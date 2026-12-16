"""ONE 联邦格式（spec/README.md）：条目、输出的写法，各站渲染、中枢、发射共用这一份。

条目和输出都是 JSON-LD：字段名是下面 CONTEXT 里定义的词（`platform` 就是 `https://one.gb.net/ns#platform`），
现成词表（ActivityStreams、schema.org、ForgeFed）有的就用现成的，没有的才放进我们的命名空间。
CONTEXT 跟着每份响应、每条消息内联给出，不引用外部 context 网址（spec 第 2 节）。
"""

from datetime import datetime, timezone
from urllib.parse import quote, unquote

from common import cfg

NS = "https://one.gb.net/ns#"

CONTEXT = [
    "https://www.w3.org/ns/activitystreams",
    {
        "one": NS,
        "schema": "http://schema.org#",
        "forge": "https://forgefed.org/ns#",
        "xsd": "http://www.w3.org/2001/XMLSchema#",
        "Output": "one:Output",
        "key": "one:key",
        "site": {"@id": "one:site", "@type": "@id"},
        "alias": "one:alias",
        "section": "one:section",
        "view": "one:view",
        "selection": {"@id": "one:selection", "@type": "@json"},
        "platform": "one:platform",
        "heat": "one:heat",
        "category": "one:category",
        "region": {"@id": "one:region", "@type": "@json"},
        "variant": "one:variant",
        "preferRegion": "one:preferRegion",
        "recent": {"@id": "one:recent", "@container": "@list"},
        "branch": "one:branch",
        "featured": "one:featured",
        "isPartOf": {"@id": "schema:isPartOf", "@type": "@id"},
        "itemReviewed": "schema:itemReviewed",
        "alternativeHeadline": "schema:alternativeHeadline",
        "datePublished": "schema:datePublished",
        "Repository": "forge:Repository",
        "Commit": "forge:Commit",
        "hash": "forge:hash",
        "committed": {"@id": "forge:committed", "@type": "xsd:dateTime"},
    },
]

# 跳转页的路径前缀，跟前端 fe/src/lib/to.ts 的 TO_PATH 一致。
TO_PATH = "/to"


def item_id(platform: str, raw) -> str:
    """条目的标识：中枢上能取回这条条目的地址，永远不变。"""
    return f"{cfg('one', 'hub')}/items/{platform}/{quote(str(raw), safe='')}"


def raw_of(item: dict) -> str:
    """条目在平台上的原始号（标识的最后一段），黑白名单按它比。"""
    return unquote(item["id"].rsplit("/", 1)[1])


def to_link(*parts) -> str:
    """站内跳转页的地址，跟前端 to.ts 的 toLink 拼法一样（每段照 encodeURIComponent 编码）。"""
    return TO_PATH + "".join("/" + quote(str(p), safe="-_.!~*'()") for p in parts)


def iso(ts: int | None) -> str | None:
    return None if not ts else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def output(section: dict, template: dict, items: list[dict], result: dict, at: int) -> dict:
    """一次选取的结果（spec 第 5 节）。`key` 是栏目在这个站上的号，渲染器按它找到栏目；`section.name` 是给人看的栏目名。"""
    return {
        "type": ["OrderedCollection", "Output"],
        "key": section["key"],
        "section": {"name": section["name"]},
        "view": section["view"],
        "selection": {"template": template, "result": result},
        "totalItems": len(items),
        "orderedItems": items,
        "published": iso(at),
    }
