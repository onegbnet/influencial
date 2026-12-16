import type { APIRoute } from 'astro';
import { sameOrigin } from '../../lib/admin';
import { chatCookie, chatToken, placeName, type ChatMessage } from '../../lib/chat';
import { backendFetch } from '../../lib/backend';

// 对话框（public/chat.js）的接口，见 lib/chat.ts。GET 给这位访客的整段对话（started 说开始过没有：没开始过的先是一张表），
// POST 发一条（开始对话的那一条可以带 name、email）；带 mail: true 是要邮件回复（Email 必填）。
// 回给页面的只有对话本身和出错的原因，后端给的别的东西不往外带。

// 发一条要等后端经 Telegram 转给所有者、转成了才回；比一般的取数等得久，免得转成了这边却当失败、访客再发一遍。
const SEND_TIMEOUT_MS = 15000;

function json(body: unknown, status = 200, cookie?: string): Response {
  const headers: Record<string, string> = { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' };
  if (cookie) headers['Set-Cookie'] = cookie;
  return new Response(JSON.stringify(body), { status, headers });
}

export const GET: APIRoute = async ({ request, locals, url }) => {
  const token = chatToken(request);
  if (!token) return json({ started: false, messages: [] });
  const r = await backendFetch(locals.runtime, `/v1/admin/chat?c=${encodeURIComponent(token)}`);
  // 后端不认这个暗号（站点库清过、对话没了）：当作没有对话，cookie 也删掉。
  if (r?.status === 404) return json({ started: false, messages: [] }, 200, chatCookie(null, url.protocol === 'https:'));
  if (!r?.ok) return json({ error: 'unavailable' }, 503);
  const body = (await r.json().catch(() => null)) as { messages?: ChatMessage[] } | null;
  return body?.messages ? json({ started: true, messages: body.messages }) : json({ error: 'unavailable' }, 503);
};

export const POST: APIRoute = async ({ request, locals, url }) => {
  if (!sameOrigin(request, url.origin)) return json({ error: 'forbidden' }, 403);
  const input = (await request.json().catch(() => null)) as { text?: unknown; page?: unknown; name?: unknown; email?: unknown; mail?: unknown } | null;
  if (!input || typeof input.text !== 'string') return json({ error: 'bad_message', message: '消息是空的' }, 400);
  const r = await backendFetch(locals.runtime, '/v1/admin/chat', {
    method: 'POST',
    body: {
      token: chatToken(request),
      mail: input.mail === true,
      text: input.text.slice(0, 5000),
      name: typeof input.name === 'string' ? input.name.slice(0, 200) : '',
      email: typeof input.email === 'string' ? input.email.slice(0, 500) : '',
      page: typeof input.page === 'string' ? input.page.slice(0, 300) : '',
      ip: request.headers.get('CF-Connecting-IP') ?? '',
      place: placeName((locals.runtime?.cf as { country?: unknown } | undefined)?.country),
    },
  }, SEND_TIMEOUT_MS);
  if (!r) return json({ error: 'failed' }, 503);
  const body = (await r.json().catch(() => ({}))) as { token?: string | null; messages?: ChatMessage[]; error?: string; message?: string };
  if (r.ok && body.messages) {
    return json({ started: true, messages: body.messages }, 200, body.token ? chatCookie(body.token, url.protocol === 'https:') : undefined);
  }
  if (r.status === 429) return json({ error: 'rate_limited' }, 429);
  if (r.status === 403 && body.error === 'unverified') return json({ error: 'unverified' }, 403);
  if (r.status === 400 && body.error === 'bad_message') return json({ error: 'bad_message', message: body.message ?? '' }, 400);
  return json({ error: 'failed' }, r.status === 503 ? 503 : 502);
};
