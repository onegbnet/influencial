import type { APIRoute } from 'astro';
import { ognbFetch } from '../../../../lib/ognb';

// B站扫码登录页的轮询：原样转给 ognb 的 /v1/admin/login/bilibili/<id>（ognb 再转给抓取进程问 B站）。
// 在 /admin 下，门锁由 middleware.ts 管。
export const GET: APIRoute = async ({ params, locals }) => {
  const r = await ognbFetch(locals.runtime, `/v1/admin/login/bilibili/${encodeURIComponent(params.id ?? '')}`);
  const headers = { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' };
  if (!r) return new Response(JSON.stringify({ error: 'ognb_unreachable' }), { status: 502, headers });
  return new Response(await r.text(), { status: r.status, headers });
};
