import type { APIRoute } from 'astro';
import { backendFetch } from '../../../../lib/backend';

// B站扫码登录页的轮询：原样转给后端的 /v1/admin/login/bilibili/<id>（后端再转给抓取进程问 B站）。
// 在 /admin 下，门锁由 middleware.ts 管。
export const GET: APIRoute = async ({ params, locals }) => {
  const r = await backendFetch(locals.runtime, `/v1/admin/login/bilibili/${encodeURIComponent(params.id ?? '')}`);
  const headers = { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' };
  if (!r) return new Response(JSON.stringify({ error: 'backend_unreachable' }), { status: 502, headers });
  return new Response(await r.text(), { status: r.status, headers });
};
