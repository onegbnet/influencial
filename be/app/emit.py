"""发射（spec 第 7 节）：把一份输出排成联邦帖子，交给中枢的发帖接口。

帖子正文是写给长毛象这类软件看的退化版：只用联邦宇宙各家都留得住的几个标签，链接和图用完整网址，图放附件。
整份输出（链接补成完整网址）同时交给中枢。输出就是 /v1/home 返回的 `outputs` 里的一项。

命令行：默认只打印会发出什么，带 --send 才真的发。
  python3 emit.py 输出.json --site https://example.org [--key 栏目号] [--comment 推荐语] [--language zh] [--send]
--send 要中枢上发帖账号的令牌（读写 statuses 和 media），放环境变量 INFLUENCIAL_HUB_TOKEN；中枢地址默认是 config.json 的 federation.hub。
"""

import argparse
import html
import json
import os
import re
import sys
import urllib.request
import uuid
from urllib.parse import urljoin

from common import cfg
from vocab import raw_of

MAX_IMAGES = 4
# 正文的字数上限（Misskey 超过 8192 会截断）和交给中枢的请求体上限（收件箱一般收不下更大的活动）。
MAX_TEXT = 8000
MAX_BYTES = 45_000
# 一帖里各条目的摘录合起来大约这么长，条目多了每条就短一些。
EXCERPT_BUDGET = 6000


# 微博链接卡片、地点签到的标记（跟前端 backend.ts 的 cleanWeibo 一样认）。
LINK_CARD = re.compile(r"\bdata-url=|url-icon|surl-text", re.I)


class EmitError(ValueError):
    """这份输出发不成帖子。"""


def clean_weibo(text: str) -> str:
    """m.weibo.cn 的原始 HTML 洗成纯文本：链接卡片、地点签到和「全文」去掉，表情换成它的文字写法。"""
    text = re.sub(r"<a\b[^>]*>((?:(?!</a>).)*)</a>",
                  lambda m: " " if LINK_CARD.search(m.group(0)) or m.group(1).strip() == "全文" else m.group(1), text, flags=re.I | re.S)
    text = re.sub(r"<img\b[^>]*?\balt=[\"']?([^\"'>\s]*)[^>]*>", r"\1", text, flags=re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    return html.unescape(re.sub(r"<[^>]*>?", "", text)).strip()


def absolute(value, base: str):
    """输出里的站内地址（`url`、`href`，以 / 开头）补成完整网址。"""
    if isinstance(value, list):
        return [absolute(v, base) for v in value]
    if not isinstance(value, dict):
        return value
    return {k: urljoin(base, v) if k in ("url", "href") and isinstance(v, str) and v.startswith("/") else absolute(v, base)
            for k, v in value.items()}


def _lines(text: str, limit: int) -> list[str]:
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return [s.strip() for s in text.split("\n") if s.strip()]


def _paragraphs(lines: list[str]) -> str:
    return "".join(f"<p>{html.escape(s)}</p>" for s in lines)


def item_html(item: dict, base: str, limit: int) -> str:
    """一个条目的正文：标题、原作的摘录或简介、最近几笔提交、出处链接。标签之间不留空白（Misskey 会把它当换行）。"""
    name = (item.get("name") or "").strip()
    out = [f"<p><strong>{html.escape(name)}</strong></p>"] if name else []
    if item.get("alternativeHeadline"):
        out.append(f"<p><em>{html.escape(item['alternativeHeadline'])}</em></p>")
    content = item.get("content") or ""
    if item.get("platform") == "weibo.quote":
        out.append(_paragraphs(_lines(clean_weibo(content), limit)))
    elif content:
        body = _paragraphs(_lines(content, limit))
        quoted = "schema:Quotation" in (item.get("type") or [])
        out.append(f"<blockquote>{body}</blockquote>" if quoted else body)
    elif item.get("summary"):
        summary = re.sub(r"\[(图片|视频|公式)\]", " ", item["summary"]).strip()
        if summary != name:
            out.append(_paragraphs(_lines(summary, limit)))
    commits = [c["summary"] for c in item.get("recent") or [] if c.get("summary")]
    if commits:
        out.append("<ul>" + "".join(f"<li>{html.escape(s)}</li>" for s in commits) + "</ul>")
    url = urljoin(base, item["url"])
    out.append(f'<p><a href="{html.escape(url)}">{html.escape(url.split("://", 1)[-1])}</a></p>')
    return "".join(out)


def _image_url(image, base: str) -> str | None:
    if not image:
        return None
    url = image.get("url")
    if isinstance(url, list):
        url = max(url, key=lambda link: link.get("width") or 0)["href"] if url else None
    return urljoin(base, url) if url else None


def item_images(item: dict, base: str) -> list[dict]:
    """一个条目能放进附件的图。自己照片库的取默认那一档大图（裸图不写尺寸），不用卡片上的小图。视频只放封面。"""
    image = item.get("image") or next((v["image"] for v in item.get("variant") or [] if v.get("image")), None)
    if image and item.get("platform") == "piwigo.photo":
        image = {**image, "url": f"/image/{raw_of(item)}"}
    images = [image] + [a for a in item.get("attachment") or [] if a.get("type") == "Image"]
    return [{"url": url, "name": (i.get("name") or item.get("name") or "")} for i in images if (url := _image_url(i, base))]


def compose(output: dict, base: str, comment: str | None = None) -> dict:
    """返回 {"content": 正文 HTML, "images": [{"url", "name"}, …], "output": 链接补全了的输出}。"""
    items = output.get("orderedItems") or []
    if not items:
        raise EmitError("这份输出里没有条目")
    # 帖子发出去就收不回访客在哪的过滤：限定了地区的条目不发。
    limited = [i["id"] for i in items if i.get("region")]
    if limited:
        raise EmitError(f"限定了地区的条目不发到联邦：{', '.join(limited)}")
    each = max(200, EXCERPT_BUDGET // len(items))
    content = _paragraphs(_lines(comment or "", MAX_TEXT)) + "".join(item_html(i, base, each) for i in items)
    if len(html.unescape(re.sub(r"<[^>]*>", "", content))) > MAX_TEXT:
        raise EmitError(f"正文超过 {MAX_TEXT} 字，少放几条或缩短推荐语")
    images = [img for i in items for img in item_images(i, base)][:MAX_IMAGES]
    return {"content": content, "images": images, "output": absolute(output, base)}


def _call(url: str, token: str, data: bytes, content_type: str) -> dict:
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": content_type, "User-Agent": "influencial-emit/1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def _upload(hub: str, token: str, image: dict) -> str:
    """把一张图传到中枢，返回它的媒体号。"""
    with urllib.request.urlopen(urllib.request.Request(image["url"], headers={"User-Agent": "influencial-emit/1"}), timeout=60) as r:
        data, ctype = r.read(), r.headers.get_content_type()
    if not ctype.startswith("image/"):
        raise EmitError(f"{image['url']} 给的不是图片（{ctype}）")
    boundary = uuid.uuid4().hex
    body = b"".join([
        f'--{boundary}\r\nContent-Disposition: form-data; name="description"\r\n\r\n'.encode(), image["name"].encode(), b"\r\n",
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="image"\r\nContent-Type: {ctype}\r\n\r\n'.encode(),
        data, f"\r\n--{boundary}--\r\n".encode()])
    return _call(f"{hub}/api/v2/media", token, body, f"multipart/form-data; boundary={boundary}")["id"]


def publish(post: dict, hub: str, token: str, language: str | None = None) -> dict:
    """把 compose 的结果发出去（公开），返回中枢给的帖子。"""
    body = {"content": post["content"], "output": post["output"]}
    if language:
        body["language"] = language
    if len(json.dumps(body, ensure_ascii=False).encode()) > MAX_BYTES:
        raise EmitError(f"帖子超过 {MAX_BYTES} 字节，少放几条")
    hub = hub.rstrip("/")
    media = [_upload(hub, token, i) for i in post["images"]]
    if media:
        body["media_ids"] = media
    return _call(f"{hub}/api/influencial/v1/publish", token, json.dumps(body, ensure_ascii=False).encode(), "application/json")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="把一份输出发成联邦帖子。默认只打印，--send 才发。")
    ap.add_argument("file", help="输出的 JSON，或整个 /v1/home 的响应；- 是标准输入")
    ap.add_argument("--site", required=True, help="这份输出所在站点的网址，站内链接和图按它补全")
    ap.add_argument("--key", help="给的是整个响应时，发哪一栏的第一份有条目的输出")
    ap.add_argument("--comment", help="推荐语")
    ap.add_argument("--language", help="帖子的语言代码")
    ap.add_argument("--hub", help="中枢网址，默认 config.json 的 federation.hub")
    ap.add_argument("--send", action="store_true", help="真的发出去")
    a = ap.parse_args(argv)
    data = json.load(sys.stdin if a.file == "-" else open(a.file, encoding="utf-8"))
    if "outputs" in data:
        data = next((o for o in data["outputs"] if o["key"] == a.key and o.get("orderedItems")), None)
        if data is None:
            ap.error("给的是整个响应：用 --key 指一个有条目的栏目")
    try:
        post = compose(data, a.site, a.comment)
        if not a.send:
            print(json.dumps({k: post[k] for k in ("content", "images")}, ensure_ascii=False, indent=2))
            return 0
        token = os.environ.get("INFLUENCIAL_HUB_TOKEN")
        if not token:
            ap.error("没有令牌：设环境变量 INFLUENCIAL_HUB_TOKEN")
        sent = publish(post, a.hub or str(cfg("federation", "hub")), token, a.language)
        print(sent.get("url") or sent.get("uri"))
        return 0
    except EmitError as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
