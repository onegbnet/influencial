import type { APIRoute } from 'astro';
import { sameOrigin } from '../../lib/admin';
import { backendFetch } from '../../lib/backend';

// 对话窗口里「发邮件」之前的邮箱验证（所有者 2026-12-11 要的）：POST {email, send}。send 不是 true 只问这个地址验证过没有；
// 是 true 就寄验证信。信和点开链接后看到的话按访客的界面语言在这里定，访客改不了。后端见 be/app/verify.py。
const SEND_TIMEOUT_MS = 15000;

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' } });

export const POST: APIRoute = async ({ request, locals, url }) => {
  if (!sameOrigin(request, url.origin)) return json({ error: 'forbidden' }, 403);
  const input = (await request.json().catch(() => null)) as { email?: unknown; send?: unknown } | null;
  if (!input || typeof input.email !== 'string') return json({ error: 'bad_message' }, 400);
  const { t } = locals;
  const r = await backendFetch(locals.runtime, '/v1/admin/mail-verify', {
    method: 'POST',
    body: {
      email: input.email.slice(0, 500),
      send: input.send === true,
      ip: request.headers.get('CF-Connecting-IP') ?? '',
      subject: t('verify.subject', { site: t('site.name') }),
      text: t('verify.text'),
      done: t('verify.done'),
    },
  }, SEND_TIMEOUT_MS);
  if (!r) return json({ error: 'failed' }, 503);
  const body = (await r.json().catch(() => ({}))) as { verified?: boolean; sent?: boolean; error?: string; message?: string };
  if (r.ok && typeof body.verified === 'boolean') return json({ verified: body.verified, sent: body.sent === true });
  if (r.status === 429) return json({ error: 'rate_limited' }, 429);
  if (r.status === 400 && body.error === 'bad_message') return json({ error: 'bad_message', message: body.message ?? '' }, 400);
  return json({ error: 'failed' }, 502);
};
