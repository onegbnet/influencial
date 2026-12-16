import type { APIRoute } from 'astro';
import { enrichBody } from '../../lib/visit';
import { backendFetch } from '../../lib/backend';

// 页面上的统计脚本（public/visit.js）回报的：屏幕宽度、触屏点数、是否自动化浏览器、标题、停留时长，补进渲染页面时
// 记下的那一条访问（见 lib/visit.ts）。脚本用 sendBeacon 发，类型不一定是 JSON，按文本读再解析。
export const POST: APIRoute = async ({ request, locals }) => {
  const text = (await request.text()).slice(0, 2000);
  let parsed: unknown = null;
  try { parsed = JSON.parse(text); } catch { /* 不是 JSON 就当没收到 */ }
  const e = enrichBody(parsed);
  if (e) {
    // 回报在页面送出去以后才到，补不补得上都不影响访客，放进 waitUntil 里做。
    const p = backendFetch(locals.runtime, `/v1/admin/visits/${e.id}`, { method: 'PUT', body: e.body });
    if (locals.runtime?.ctx) locals.runtime.ctx.waitUntil(p);
    else await p;
  }
  return new Response(null, { status: 204, headers: { 'Cache-Control': 'no-store' } });
};
