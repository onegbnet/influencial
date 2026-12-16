// 发到站点邮箱（下面写作 hi@）的邮件（所有者 2026-12-09 要的）：站点域名的邮件转发（Cloudflare Email Routing）把它交给这个 Worker。
// 这里不拆信、不存，原样交给 ognb（POST /v1/mail/inbound），由 ognb 转到所有者的 Telegram（be/app/mail.py）；所有者在 Telegram 里回复，
// ognb 经 Mailgun 以 hi@ 回信，不经过这里。
// ognb 回 2xx：转好了。回 422：这封不转（发件域验证不过、太大），回对方永久拒收（setReject，5xx）。
// 别的（ognb、Telegram 临时不行）：抛错，Cloudflare 回对方 4xx，对方的邮件服务器稍后重发——不悄悄丢信。
// 不拆信是为了几乎不耗 CPU（免费计划每次只有 10 毫秒），拆信、读验证结果都在 ognb 里用 Python 的邮件库做。
export default {
  async email(message, env) {
    // 定长的流：请求带上 Content-Length，ognb 那边按长度读。
    const { readable, writable } = new FixedLengthStream(message.rawSize);
    const piping = message.raw.pipeTo(writable);
    const url = `${env.OGNB_API_BASE}/v1/mail/inbound?from=${encodeURIComponent(message.from)}`;
    const res = await fetch(url, {
      method: 'POST',
      body: readable,
      headers: { Authorization: `Bearer ${env.OGNB_MAIL_TOKEN}`, 'Content-Type': 'message/rfc822' },
    });
    await piping;
    if (res.ok) return;
    // SMTP 的回复只能是 ASCII，原因不往外说。
    if (res.status === 422) {
      message.setReject('Message refused');
      return;
    }
    throw new Error(`ognb ${res.status}`);
  },
};
