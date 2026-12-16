import type { APIRoute } from 'astro';
import { backendFetch } from '../../../lib/backend';

// 后台统计页的数据：查询原样转给后端的 /v1/admin/stats（管理令牌，见 lib/backend.ts），带上本站主机名——
// 后端只统计这个站的访问（预览站、正式站分开），也拿它判断哪些来源算站内。在 /admin 下，门锁由 middleware.ts 管。
export const GET: APIRoute = async ({ url, locals }) => {
  const qs = new URLSearchParams(url.search);
  qs.set('selfHost', url.hostname);
  const r = await backendFetch(locals.runtime, `/v1/admin/stats?${qs}`);
  const headers = { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' };
  if (!r) return new Response(JSON.stringify({ error: 'backend_unreachable' }), { status: 502, headers });
  return new Response(await r.text(), { status: r.status, headers });
};
