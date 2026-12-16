"""发到站点邮箱（config.json 的 mail.address，下面写作 hi@）的邮件（所有者 2026-12-09 要的）：不存信，收到就转到所有者的 Telegram；他在 Telegram 里对着那条「回复」，
就以 hi@ 回一封邮件。

收：站点域名的邮件转发（Cloudflare Email Routing）把发给 hi@ 的信交给 Worker（仓库的 mail/），Worker 不拆信，原样交给接口进程
（POST /v1/mail/inbound），接口进程转给抓取进程（inbox.py 的 POST /mail/send），这里拆开（parse），用对话框那个机器人发给所有者
（telegram.send_mail）。
回：所有者对着那几条消息「回复」，机器人（telegram.handle）从被回复的那条里读出回给谁、主题、原信的编号（reply_info），经 Mailgun 发出去（send_reply）。

不存：信的内容、地址都不落库、不写日志。回信要的几样写在每条消息开头「✉️ 邮件」那个链接里（link_prefix() 后面那段），所有者回复时
Telegram 把被回复的那条连同链接原样带回来。Telegram 自己留着聊天记录，Mailgun 按它的规矩留几天发信记录。

发件人验证：Cloudflare 在交给 Worker 之前核过 SPF、DKIM、DMARC，结果写在它加在最上面的那一行 Authentication-Results 里
（authserv-id 是 mx.cloudflare.net）。只认最上面那一行：下面的可能是发信人自己写的。SPF、DKIM 都不过的 Cloudflare 自己已经拒了；
DMARC 不过的（冒用别人的域名）按 config.json 的 mail.reject_dmarc_fail 拒掉，没有 DMARC 结论的照转，消息里标出来。
"""

import base64
import email
import email.utils
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from email import policy
from email.header import Header, decode_header, make_header
from html.parser import HTMLParser

import creds
from common import cfg

KEY_ENV = "MAILGUN_API_KEY"
AUTHSERV = "mx.cloudflare.net"
# 对话窗口里要邮件回复的消息没有主题，用站名；回给访客的信主题就是「Re: 站名」。
# Telegram 一条消息最多 4096 个字（按 UTF-16 数），开头的「✉️ 邮件 · 谁 · 主题」也算在里面，正文每段留够余量。
PART_UNITS = 3600
SUBJECT_MAX = 200
NAME_MAX = 100
# 链接里带的原信编号：References 只留最后几个，链接太长 Telegram 不收。
REFS_KEEP = 3
ID_MAX = 300
ADDR_RE = re.compile(r"^[^\s@<>\"(),;:]+@[^\s@<>\"(),;:]+\.[^\s@<>\"(),;:]+$")
AUTH_RE = re.compile(r"\b(spf|dkim|dmarc)=([a-z]+)", re.I)
# Mailgun 的钥匙：新的是「32 位-8 位-8 位」十六进制，老的是 key- 加 32 位。后台 API keys 那一页每行前面还有个 Key ID（8 位-8 位），
# 整行复制会把它连着钥匙一起粘进来，所以从粘贴的值里认出钥匙那一段来用。
MAILGUN_KEY_RE = re.compile(r"\b(?:[0-9a-f]{32}-[0-9a-f]{8}-[0-9a-f]{8}|key-[0-9a-f]{32})\b")


class Refused(Exception):
    """这封信不转（验证不过、格式认不出）：Worker 回对方一个永久的拒收。"""


class SendError(Exception):
    """信没发出去，说明给所有者看。"""


# ---- 收 ----

def _utf16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


class _Text(HTMLParser):
    """只有网页格式的信：取出文字，块级元素换行，脚本、样式丢掉。"""
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "table", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_text(s: str) -> str:
    p = _Text()
    p.feed(s)
    p.close()
    lines = [" ".join(line.split()) for line in "".join(p.out).splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _auth(msg) -> dict | None:
    """Cloudflare 的验证结果：只看最上面那一行 Authentication-Results，而且要是 mx.cloudflare.net 加的；没有就是 None。"""
    try:
        fields = msg.get_all("Authentication-Results") or []
    except Exception:
        return None
    if not fields:
        return None
    first = str(fields[0])
    if first.split(";", 1)[0].strip().lower() != AUTHSERV:
        return None
    out: dict[str, str] = {}
    for k, v in AUTH_RE.findall(first):
        out.setdefault(k.lower(), v.lower())
    return out


def _display_name(raw: str, parsed: str) -> str:
    """地址里的显示名。长名字常被切成几段 RFC 2047 编码，按标准段与段之间的空白要去掉，
    Python 的地址解析器却把它留成空格（域名中间多出一个空格），所以有编码段就自己解。"""
    if "=?" not in raw:
        return parsed
    try:
        n, _ = email.utils.parseaddr(re.sub(r"\r?\n[ \t]", " ", raw))
        return str(make_header(decode_header(n))) if n else parsed
    except Exception:
        return parsed


def _addr(msg, name: str) -> tuple[str, str] | None:
    try:
        h = msg[name]
        if h is None:
            return None
        addrs = getattr(h, "addresses", None)
        if addrs:
            a = addrs[0]
            raw = next((v for k, v in msg.raw_items() if k.lower() == name.lower()), "")
            return (_display_name(raw, str(a.display_name or "")), str(a.addr_spec or ""))
        n, a = email.utils.parseaddr(str(h))
        return (n, a)
    except Exception:
        return None


def _header(msg, name: str) -> str:
    try:
        v = msg[name]
    except Exception:
        return ""
    return " ".join(str(v).split()) if v is not None else ""


def _body_part(msg):
    try:
        return msg.get_body(preferencelist=("plain", "html"))
    except Exception:
        return None


def _body(part) -> str:
    if part is None:
        return ""
    try:
        text = part.get_content()
    except Exception:
        raw = part.get_payload(decode=True) or b""
        text = raw.decode(part.get_content_charset() or "utf-8", "replace")
    if not isinstance(text, str):
        return ""
    if part.get_content_type() == "text/html":
        text = html_text(text)
    return text.replace("\r\n", "\n").strip()


def _attachments(msg, body_part) -> tuple[list[dict], int]:
    """附件：名字、类型、内容。整封信每一部分都看（转发来的信、嵌在 multipart/related 里的也在内）：正文那一部分不算；
    正文里嵌着的图（不是 attachment、带 Content-ID 的图片）只数一下有几张；别的有文件名或标成 attachment 的算附件。"""
    out, inline = [], 0
    try:
        parts = list(msg.walk())
    except Exception:
        return [], 0
    for part in parts:
        if part.is_multipart() or part is body_part:
            continue
        ctype = part.get_content_type()
        disp = part.get_content_disposition()
        if disp != "attachment" and part.get("Content-ID") and ctype.startswith("image/"):
            inline += 1
            continue
        if disp != "attachment" and not part.get_filename():
            continue
        try:
            data = part.get_payload(decode=True)
        except Exception:
            data = None
        if not isinstance(data, bytes):
            continue
        name = part.get_filename() or f"附件.{ctype.split('/')[-1] or 'bin'}"
        out.append({"name": " ".join(str(name).split())[:200], "mime": ctype, "data": data})
    return out, inline


def parse(raw: bytes, envelope_from: str = "") -> dict:
    """拆一封信。回：谁发的、回给谁、主题、原信编号、正文、附件、验证结果。拆不出发件地址、DMARC 不过（按设置）的抛 Refused。"""
    msg = email.message_from_bytes(raw, policy=policy.default)
    auth = _auth(msg)
    if auth and auth.get("dmarc") == "fail" and cfg("mail", "reject_dmarc_fail"):
        raise Refused("DMARC 验证不过")
    frm = _addr(msg, "From") or ("", "")
    name, addr = " ".join(frm[0].split())[:NAME_MAX], frm[1].strip()
    if not ADDR_RE.match(addr):
        addr = envelope_from.strip()
    if not ADDR_RE.match(addr):
        raise Refused("认不出发件地址")
    rt = _addr(msg, "Reply-To")
    reply_to = rt[1].strip() if rt and ADDR_RE.match(rt[1].strip()) else addr
    mid = _header(msg, "Message-ID")[:ID_MAX]
    refs = _header(msg, "References").split()
    body_part = _body_part(msg)
    attachments, inline = _attachments(msg, body_part)
    return {
        "name": name, "from": addr, "reply_to": reply_to,
        "subject": _header(msg, "Subject")[:SUBJECT_MAX],
        "message_id": mid if mid.startswith("<") else "",
        "references": " ".join(r for r in refs[-REFS_KEEP:] if r.startswith("<") and len(r) <= ID_MAX),
        "text": _body(body_part), "attachments": attachments, "inline_images": inline, "auth": auth,
    }


def link_prefix() -> str:
    """每条邮件消息开头那个链接的前半段，后面接回信要的几样。"""
    return f"https://{cfg('instance', 'domain')}/#mail="


def site_subject() -> str:
    """回信主题里的站名。"""
    return str(cfg("instance", "name"))


def reply_link(m: dict) -> str:
    info = {"t": m["reply_to"], "s": m["subject"], "m": m["message_id"], "r": m["references"]}
    raw = json.dumps(info, ensure_ascii=False, separators=(",", ":")).encode()
    return link_prefix() + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _split(text: str, units: int) -> list[str]:
    """按 UTF-16 长度切段，尽量切在换行处。"""
    parts, cur, n = [], [], 0
    for line in text.split("\n"):
        while _utf16(line) > units:
            # 一行就超长：按字硬切。
            cut, k = 0, 0
            for i, ch in enumerate(line):
                k += _utf16(ch)
                if k > units - n:
                    cut = i
                    break
            if cut == 0 and cur:
                parts.append("\n".join(cur))
                cur, n = [], 0
                continue
            cur.append(line[:cut])
            parts.append("\n".join(cur))
            cur, n, line = [], 0, line[cut:]
        add = _utf16(line) + (1 if cur else 0)
        if n + add > units and cur:
            parts.append("\n".join(cur))
            cur, n, add = [], 0, _utf16(line)
        cur.append(line)
        n += add
    if cur:
        parts.append("\n".join(cur))
    return parts or [""]


def _size(n: int) -> str:
    if n >= 1 << 20:
        return f"{n / (1 << 20):.1f} MB"
    return f"{max(1, round(n / 1024))} KB"


def telegram_parts(m: dict, max_parts: int) -> list[str]:
    """发给所有者的几条消息（Telegram 的 HTML 格式）。每条开头都是带着回信信息的「✉️ 邮件」链接，对着哪一条回复都行。"""
    link = html.escape(reply_link(m), quote=True)
    who = " ".join(x for x in (m["name"], f"<{m['from']}>") if x)
    head = [f'<a href="{link}">✉️ 邮件</a> · {html.escape(who, quote=False)}']
    if m["reply_to"] != m["from"]:
        head.append(f"回信会发给 {html.escape(m['reply_to'], quote=False)}")
    head.append(f"主题：{html.escape(m['subject'] or '（没有主题）', quote=False)}")
    if m["attachments"]:
        head.append("附件：" + "、".join(f"{a['name']}（{_size(len(a['data']))}）" for a in m["attachments"]))
    if m["inline_images"]:
        head.append(f"正文里嵌的 {m['inline_images']} 张图没转过来")
    auth = m["auth"]
    if auth is None:
        head.append("（没拿到发件域的验证结果）")
    elif auth.get("dmarc") != "pass":
        head.append("（发件域没有通过 DMARC 验证，留意是不是冒名的）")
    body = m["text"] or "（正文是空的）"
    chunks = _split(body, PART_UNITS)
    dropped = 0
    if len(chunks) > max_parts:
        dropped = sum(len(c) for c in chunks[max_parts:])
        chunks = chunks[:max_parts]
    out = []
    for i, c in enumerate(chunks):
        top = "\n".join(head) if i == 0 else f'<a href="{link}">✉️ 邮件（续 {i + 1}/{len(chunks)}）</a>'
        text = f"{top}\n\n{html.escape(c, quote=False)}"
        if dropped and i == len(chunks) - 1:
            text += f"\n\n……（后面还有约 {dropped} 字没转过来）"
        out.append(text)
    return out


def attachment_caption(m: dict, a: dict) -> str:
    link = html.escape(reply_link(m), quote=True)
    return f'<a href="{link}">📎 附件</a> · {html.escape(a["name"], quote=False)}'


# ---- 回 ----

def reply_info(msg: dict) -> dict | None:
    """被回复的那条（Telegram 的 message）是不是转过来的邮件：是就从「✉️ 邮件」链接里读出回给谁、主题、原信编号。"""
    for key in ("entities", "caption_entities"):
        for e in msg.get(key) or []:
            url = str((e or {}).get("url") or "")
            if (e or {}).get("type") != "text_link" or not url.startswith(link_prefix()):
                continue
            s = url[len(link_prefix()):]
            try:
                d = json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
            except (ValueError, TypeError):
                return None
            if not isinstance(d, dict) or not isinstance(d.get("t"), str) or not ADDR_RE.match(d["t"]):
                return None
            return {"to": d["t"], "subject": str(d.get("s") or "")[:SUBJECT_MAX],
                    "message_id": str(d.get("m") or "")[:ID_MAX], "references": str(d.get("r") or "")}
    return None


def from_header(name: str, addr: str) -> str:
    """发信人。显示名不是纯 ASCII 就按 RFC 2047 编码，切成每段不超过 75 个字符的几段：一整段放不下的长名字超出标准，有的收件端不认。"""
    if not name or name.isascii():
        return email.utils.formataddr((name, addr))
    return f"{Header(name, 'utf-8').encode(maxlinelen=75).replace(chr(10), '')} <{addr}>"


def reply_fields(info: dict, text: str) -> list[tuple[str, str]]:
    """交给 Mailgun 的字段：以 hi@ 的名义回给对方，主题前加「Re:」，接在原信的串里。"""
    subject = info["subject"]
    if not re.match(r"(?i)^re\s*:", subject):
        subject = f"Re: {subject}" if subject else "Re:"
    fields = [("from", from_header(cfg("mail", "display_name"), cfg("mail", "address"))), ("to", info["to"]), ("subject", subject), ("text", text)]
    if info["message_id"]:
        refs = " ".join(x for x in (info["references"], info["message_id"]) if x)
        fields += [("h:In-Reply-To", info["message_id"]), ("h:References", refs)]
    return fields


def mailgun_key(pasted: str) -> str:
    """后台填的值里认出 Mailgun 钥匙那一段；认不出就原样用（格式变了也不至于用不了）。"""
    m = MAILGUN_KEY_RE.search(pasted)
    return m.group(0) if m else pasted


def send_reply(info: dict, text: str) -> None:
    _post(reply_fields(info, text))


def send_plain(to: str, subject: str, text: str) -> None:
    """以 hi@ 发一封纯文字的信（邮箱验证用）。"""
    _post([("from", from_header(cfg("mail", "display_name"), cfg("mail", "address"))), ("to", to), ("subject", subject), ("text", text)])


def _post(fields: list[tuple[str, str]]) -> None:
    key = mailgun_key(creds.get(KEY_ENV))
    if not key:
        raise SendError("还没填 Mailgun 的钥匙")
    url = f"{cfg('mail', 'mailgun_api').rstrip('/')}/{cfg('mail', 'mailgun_domain')}/messages"
    auth = base64.b64encode(f"api:{key}".encode()).decode()
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST",
                                 headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read(1 << 16)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise SendError("Mailgun 说钥匙不对")
        try:
            why = str(json.loads(e.read(1 << 16)).get("message") or "")
        except (ValueError, OSError, AttributeError):
            why = ""
        raise SendError(f"Mailgun 拒绝了：{e.code} {why}"[:300])
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SendError(f"连不上 Mailgun（{type(getattr(e, 'reason', None) or e).__name__}）")
