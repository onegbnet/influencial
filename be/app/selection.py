"""选取（spec 第 6 节）：从一个平台的条目里，先按这个站的黑白名单圈出基础条目、去掉这位访客所在地区看不到的，
再照选取模板挑。每次请求现场挑（所有者 2026-12-15 定的：随机要真随机，不预取）。

模板是一段 JSON，认这几种写法（首页各栏原来在前端的挑法，都是所有者定的，原样搬过来）：
- `{"count": N}`：均等地随机挑 N 条（不够就有几条给几条），`count` 省略是 1。
- `{"fill": N}`：跟 count 一样，只是条数是 N 减去这一栏前面几格已经挑出的条数（影像一行一共 5 格，照片补满剩下的）。
- `{"all": true, "sort": [{"by": 字段, "order": "asc"|"desc"}]}`：全部列出，按字段排（没有这个字段的排在最后），sort 可省。
- `{"pool_by": 字段}`：先在这个字段的各个值之间均等地定一个池，再在池子里均等地挑一条；字段是列表的，条目在每个值的池子里各算一次。
  字段可以写成 `context.id` 这样往下取。结果里 `pool` 是定下的那个值。
- `{"where": {字段: 值}}`：只在字段等于这个值的条目里挑，跟上面几种一起用。
- `{"modes": [{"name": …, 别的写法…}, …]}`：先在挑得出东西的几种模式之间均等地定一种，再照那种挑。结果里 `mode` 是它的 name。
- `{"pools": [...], "pick_pool": "uniform", "coin": {...}, "expand": {...}}`：先定池再加权（知乎回答用，所有者定的规则，见 CLAUDE.md「加权随机」）：
  掷骰定池（空的池子不算）；掷硬币，反面在池子里均等地挑，正面先圈子池、再按热度的分位加权挑（0 分的不参与），
  圈出的有热度的不到 2 条就往前扩一轮，扩到头还不够，有 1 条挑它、没有就在池子里均等地挑。池子三种：
  `{"kind": "time", "within_days": 30, "max_days": 365}` 最近 N 天发布的（正面每轮多扩 expand.days 天，最多到 max_days）；
  `{"kind": "heat", "top": 100, "window": "half_year"}` 热度前 N 名（正面先取半年窗口里的，每轮往前多扩 expand.half_years 个半年）；
  `{"kind": "random", "sample": 30, "max_sample": 90}` 随机样本（正面每轮多用 expand.sample 条，最多 max_sample 条）。
  结果里 `pool` 是池子的 name，`coin` 是 heads / tails。
认不出的写法报错，不悄悄按别的规则挑。
"""

import json
import random
import time
from datetime import datetime, timedelta, timezone

import store
from vocab import raw_of

_rng = random.SystemRandom()
BEIJING = timezone(timedelta(hours=8))
# 正面加权时分位的下限和上限没写时用这个（所有者定的 10% 和 90%）。
DEFAULT_CLAMP = (0.1, 0.9)


class BadTemplate(ValueError):
    """模板里有认不出的写法。宁可报错，也不悄悄按别的规则挑。"""


def base_list(sconn, cell: dict, items: list[dict]) -> list[dict]:
    """黑白名单：`allow` / `deny` 是这个站点库里一个键的名字，值是原始号的 JSON 列表（后台勾选存的就是这个）。
    `allow` 的键还没存过就是一个都没选。"""
    if "allow" in cell:
        saved = store.kv_get(sconn, cell["allow"])
        allow = {str(x) for x in json.loads(saved)} if saved else set()
        items = [i for i in items if raw_of(i) in allow]
    if "deny" in cell:
        saved = store.kv_get(sconn, cell["deny"])
        deny = {str(x) for x in json.loads(saved)} if saved else set()
        items = [i for i in items if raw_of(i) not in deny]
    return items


def for_region(items: list[dict], region: str | None) -> list[dict]:
    """去掉这个地区看不到的条目。条目的 `region` 是 `{"only": [...]}` 或 `{"deny": [...]}`（ISO 3166 代码，大陆是 CN）；
    访客地区不知道时当它不在任何一个列表里。"""
    def ok(i: dict) -> bool:
        r = i.get("region")
        if not r:
            return True
        if "only" in r and region not in r["only"]:
            return False
        return not ("deny" in r and region in r["deny"])
    return [i for i in items if ok(i)]


def field(item: dict, path: str):
    """按 `a.b` 往下取字段，取不到是 None。"""
    v = item
    for k in path.split("."):
        if not isinstance(v, dict):
            return None
        v = v.get(k)
    return v


KNOWN = {"all", "sort", "count", "fill", "pool_by", "where", "modes", "name", "pools", "pick_pool", "coin", "expand"}


def run(template: dict, items: list[dict], rng=_rng, prior: int = 0, now: float | None = None) -> tuple[list[dict], dict]:
    """照模板挑，返回挑中的条目和这一次的结果（写进输出的 selection.result）。prior 是这一栏前面几格已经挑出的条数（fill 用）。"""
    if not isinstance(template, dict):
        raise BadTemplate(f"模板要是对象：{template!r}")
    extra = set(template) - KNOWN
    if extra:
        raise BadTemplate(f"模板里有认不出的项：{', '.join(sorted(extra))}")
    if "modes" in template:
        return _modes(template, items, rng, prior, now)
    if "where" in template:
        items = _where(template["where"], items)
    if "pools" in template:
        return _weighted(template, items, rng, time.time() if now is None else now)
    if template.get("all"):
        return _sorted(items, template.get("sort") or []), {"pick": "all"}
    if "sort" in template:
        raise BadTemplate("sort 只跟 all 一起用")
    if "pool_by" in template:
        if template.get("count", 1) != 1:
            raise BadTemplate("pool_by 只挑一条")
        return _pool_by(template["pool_by"], items, rng)
    if "fill" in template:
        if "count" in template:
            raise BadTemplate("fill 和 count 不能一起用")
        total = _positive(template["fill"], "fill")
        count = total - prior
        if count <= 0:
            return [], {"pick": "uniform"}
    else:
        count = _positive(template.get("count", 1), "count")
    return rng.sample(items, min(count, len(items))), {"pick": "uniform"}


def _positive(v, name: str) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        raise BadTemplate(f"{name} 要是正整数：{v!r}")
    return v


def _where(cond, items: list[dict]) -> list[dict]:
    if not isinstance(cond, dict):
        raise BadTemplate(f"where 要是对象：{cond!r}")
    return [i for i in items if all(field(i, k) == v for k, v in cond.items())]


def _modes(template: dict, items: list[dict], rng, prior: int, now) -> tuple[list[dict], dict]:
    if set(template) != {"modes"}:
        raise BadTemplate("modes 不跟别的写法放在同一层")
    modes = template["modes"]
    if not isinstance(modes, list) or not modes or not all(isinstance(m, dict) and isinstance(m.get("name"), str) for m in modes):
        raise BadTemplate("modes 要是带 name 的模板列表")
    # 挑不出东西的模式不参与（比如一部代表作品都没指定，就只有「全部列出」）。
    usable = [m for m in modes if (_where(m["where"], items) if "where" in m else items)]
    if not usable:
        return [], {}
    mode = usable[rng.randrange(len(usable))]
    chosen, result = run({k: v for k, v in mode.items() if k != "name"}, items, rng, prior, now)
    return chosen, {"mode": mode["name"], **result}


def _pool_by(path, items: list[dict], rng) -> tuple[list[dict], dict]:
    if not isinstance(path, str):
        raise BadTemplate(f"pool_by 要是字段名：{path!r}")
    pools: dict = {}
    for i in items:
        v = field(i, path)
        for key in (v if isinstance(v, list) else [v]):
            if key is not None and key != "":
                pools.setdefault(key, []).append(i)
    if not pools:
        return [], {"pick": "uniform"}
    keys = list(pools)
    key = keys[rng.randrange(len(keys))]
    pool = pools[key]
    return [pool[rng.randrange(len(pool))]], {"pick": "uniform", "pool": key}


def _sorted(items: list[dict], keys: list[dict]) -> list[dict]:
    out = list(items)
    # 后面的键先排，前面的键最后排、说了算（排序是稳定的）。
    for k in reversed(keys):
        f, desc = k.get("by"), k.get("order", "asc") == "desc"
        if not isinstance(f, str) or k.get("order", "asc") not in ("asc", "desc") or set(k) - {"by", "order"}:
            raise BadTemplate(f"sort 的写法不对：{k!r}")
        have = [i for i in out if field(i, f) is not None]
        missing = [i for i in out if field(i, f) is None]
        out = sorted(have, key=lambda i: field(i, f), reverse=desc) + missing
    return out


# ---- 先定池再加权 ----

def _ts(item: dict) -> float | None:
    p = item.get("published")
    if not p:
        return None
    try:
        return datetime.fromisoformat(p.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def beijing_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, BEIJING).strftime("%Y-%m-%d")


def half_year_window(now: float) -> tuple[str, str]:
    """最火池的「时间池」用的半年窗口（北京时间，所有者定的）：刚开始的半年内容还没攒够热度，所以往回错开——
    1–3 月取上一年下半年，4–9 月取当年上半年，10–12 月取当年下半年。返回 [起, 止) 两个 YYYY-MM-DD。"""
    today = beijing_date(now)
    y, m = int(today[:4]), int(today[5:7])
    if m <= 3:
        return f"{y - 1}-07-01", f"{y}-01-01"
    if m <= 9:
        return f"{y}-01-01", f"{y}-07-01"
    return f"{y}-07-01", f"{y + 1}-01-01"


def shift_half_years(date: str, k: int) -> str:
    """把半年窗口的起点（YYYY-01-01 或 YYYY-07-01）往前（k 为负）或往后挪 k 个半年。"""
    n = int(date[:4]) * 2 + (1 if date[5:7] == "07" else 0) + k
    return f"{n // 2}-{'07' if n % 2 else '01'}-01"


def quantile_weights(scores: list[float], clamp: tuple[float, float]) -> list[float]:
    """分数换成封顶封底的分位权重：分位取中位排名（并列的分位相同），分数 ≤ 0 的权重为 0、也不参与排位。"""
    lo, hi = clamp
    pos = sorted(v for v in scores if v > 0)
    out = []
    for v in scores:
        if v <= 0:
            out.append(0.0)
            continue
        below = sum(1 for x in pos if x < v)
        same = sum(1 for x in pos if x == v)
        out.append(min(hi, max(lo, (below + same / 2) / len(pos))))
    return out


def _heat(item: dict) -> float:
    h = item.get("heat")
    return float(h) if isinstance(h, (int, float)) and not isinstance(h, bool) else 0.0


def _plan(spec: dict, expand: dict, items: list[dict], rng, now: float):
    """一个池子：返回 (池子里的条目, heads(round))。heads 给出正面第 round 轮圈的子池，扩到头了是 None。"""
    kind = spec.get("kind")
    if kind == "time":
        days, step, top = spec.get("within_days"), expand.get("days", spec.get("within_days")), spec.get("max_days")
        for name, v in (("within_days", days), ("expand.days", step), ("max_days", top)):
            _positive(v, name)
        dated = [(i, now - t) for i in items if (t := _ts(i)) is not None]
        wide = [(i, age) for i, age in dated if age <= top * 86400]
        oldest = max((age for _, age in wide), default=0)
        within = lambda d: [i for i, age in wide if age <= d * 86400]  # noqa: E731
        return within(days), lambda r: None if r > 0 and (days + (r - 1) * step) * 86400 >= oldest else within(days + r * step)
    if kind == "heat":
        top, step = _positive(spec.get("top"), "top"), _positive(expand.get("half_years", 1), "expand.half_years")
        if spec.get("window") != "half_year":
            raise BadTemplate(f"heat 池的 window 现在只认 half_year：{spec.get('window')!r}")
        ranked = sorted((i for i in items if _heat(i) > 0), key=lambda i: (_heat(i), i["id"]), reverse=True)[:top]
        frm, to = half_year_window(now)
        dated = [(i, beijing_date(t)) for i in ranked if (t := _ts(i)) is not None]
        oldest = min((d for _, d in dated), default=to)
        window = lambda a: [i for i, d in dated if a <= d < to]  # noqa: E731
        return ranked, lambda r: None if r > 0 and shift_half_years(frm, -(r - 1) * step) <= oldest else window(shift_half_years(frm, -r * step))
    if kind == "random":
        base, step, most = spec.get("sample"), expand.get("sample", spec.get("sample")), spec.get("max_sample", spec.get("sample"))
        for name, v in (("sample", base), ("expand.sample", step), ("max_sample", most)):
            _positive(v, name)
        sample = rng.sample(items, min(most, len(items)))
        return sample[:base], lambda r: None if r > 0 and base + (r - 1) * step >= len(sample) else sample[:base + r * step]
    raise BadTemplate(f"池子的 kind 认不出：{kind!r}")


def _heads_clamp(coin) -> tuple[float, float]:
    """硬币正面的加权写法：现在只认按热度分位加权、0 分的不参与。"""
    want = {"tails": "uniform"}
    if not isinstance(coin, dict) or coin.get("tails") != want["tails"] or set(coin) != {"tails", "heads"}:
        raise BadTemplate(f"coin 的写法不对：{coin!r}")
    factors = (coin["heads"] or {}).get("factors") if isinstance(coin["heads"], dict) else None
    if not isinstance(factors, list) or len(factors) != 1 or set(factors[0]) != {"heat"}:
        raise BadTemplate(f"coin.heads 现在只认一个 heat 因子：{coin['heads']!r}")
    h = factors[0]["heat"]
    if h.get("by") != "quantile" or h.get("skip_zero") is not True or set(h) - {"by", "clamp", "skip_zero"}:
        raise BadTemplate(f"heat 因子现在只认按分位、跳过 0 分：{h!r}")
    lo, hi = h.get("clamp", DEFAULT_CLAMP)
    return float(lo), float(hi)


def _weighted(template: dict, items: list[dict], rng, now: float) -> tuple[list[dict], dict]:
    if template.get("pick_pool", "uniform") != "uniform":
        raise BadTemplate("pick_pool 现在只认 uniform")
    if set(template) - {"pools", "pick_pool", "coin", "expand", "where"}:
        raise BadTemplate("pools 不跟 all、count、pool_by 一起用")
    clamp = _heads_clamp(template.get("coin"))
    expand = template.get("expand") or {}
    plans = []
    for spec in template["pools"]:
        name = spec.get("name") if isinstance(spec, dict) else None
        if not isinstance(name, str) or set(spec) - {"name", "kind", "within_days", "max_days", "top", "window", "sample", "max_sample"}:
            raise BadTemplate(f"池子的写法不对：{spec!r}")
        base, heads = _plan(spec, expand.get(name) or {}, items, rng, now)
        plans.append((name, base, heads))
    usable = [p for p in plans if p[1]]
    if not usable:
        return [], {}
    name, base, heads = usable[rng.randrange(len(usable))]
    if rng.random() < 0.5:
        sub: list[dict] = []
        for r in range(1000):
            nxt = heads(r)
            if nxt is None:
                break
            sub = nxt
            if sum(1 for x in sub if _heat(x) > 0) > 1:
                break
        weights = quantile_weights([_heat(x) for x in sub], clamp)
        total = sum(weights)
        if total > 0:
            r = rng.random() * total
            for x, w in zip(sub, weights):
                r -= w
                if r < 0 and w > 0:
                    return [x], {"pool": name, "coin": "heads"}
            # 浮点累减可能差一丝没减到负数，那就是最后一个权重大于 0 的。
            return [next(x for x, w in reversed(list(zip(sub, weights))) if w > 0)], {"pool": name, "coin": "heads"}
    return [base[rng.randrange(len(base))]], {"pool": name, "coin": "tails"}
