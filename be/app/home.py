"""首页：按 config.json 的 `home.sections` 一栏栏现场选取，给出输出（spec 第 5 节）。前端只管照输出渲染。

一栏是若干格（`cells`），一格产出一份输出，写法：
- `source`：平台号，或几个平台号的列表（几个平台的条目合成一个池子，比如思想栏的微博语录和知乎摘录）；
- `allow` / `deny`：站点库里黑白名单的键（selection.base_list）；
- `deny_used_by`：平台号，那个平台的条目 `isPartOf` 指到的条目不要（选进思想的知乎回答，动态栏知乎那格不放）；
- `require`：字段名列表，没有这些字段的条目不要（卡片上没有图、没有日期就不放）；
- `template`：选取模板（selection.run）。
一栏里各格按先后挑，`fill` 模板按这一栏前面几格已经挑出的条数补满。
"""

import items
import selection
from common import cfg, now
from vocab import CONTEXT, output

CELL_KEYS = {"source", "allow", "deny", "deny_used_by", "require", "template"}


class UnknownSection(LookupError):
    pass


class BadCell(ValueError):
    pass


def home(conn, sconn, region: str | None, only: str | None = None) -> dict:
    """`region` 是访客所在地区（Cloudflare 给的国家代码）；`only` 给了就只选这一栏（首页上换一栏时用）。"""
    sections = cfg("home", "sections")
    if only and not any(s["key"] == only for s in sections):
        raise UnknownSection(only)
    at, outs, loaded = now(), [], {}

    def load(platform: str) -> list[dict]:
        if platform not in loaded:
            loaded[platform] = items.load(conn, sconn, platform)
        return loaded[platform]

    for sec in sections:
        if only and sec["key"] != only:
            continue
        chosen_here = 0
        for cell in sec["cells"]:
            extra = set(cell) - CELL_KEYS
            if extra:
                raise BadCell(f"{sec['key']} 栏的格里有认不出的项：{', '.join(sorted(extra))}")
            sources = cell["source"] if isinstance(cell["source"], list) else [cell["source"]]
            pool = [i for s in sources for i in load(s)]
            pool = selection.base_list(sconn, cell, pool)
            if "deny_used_by" in cell:
                used = {i.get("isPartOf") for i in load(cell["deny_used_by"])}
                pool = [i for i in pool if i["id"] not in used]
            for f in cell.get("require") or []:
                pool = [i for i in pool if selection.field(i, f) not in (None, "", [])]
            pool = selection.for_region(pool, region)
            chosen, result = selection.run(cell["template"], pool, prior=chosen_here)
            chosen_here += len(chosen)
            outs.append(output(sec, cell["template"], chosen, result, at))
    return {"@context": CONTEXT, "outputs": outs}
