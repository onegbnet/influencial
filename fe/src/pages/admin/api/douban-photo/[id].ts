import type { APIRoute } from 'astro';
import { backendFetch } from '../../../../lib/backend';

// 后台「作品」Tab 里人物图库的缩略图：/admin/api/douban-photo/{图片号}，经后端取（豆瓣图床有防盗链，浏览器直接拿不到；
// 图库里还没被选中的图也不对外公开）。在 /admin 下，门锁由 middleware.ts 管。
export const GET: APIRoute = async ({ params, locals }) => {
  const id = params.id ?? '';
  if (!/^\d{1,20}$/.test(id)) return new Response(null, { status: 404 });
  const r = await backendFetch(locals.runtime, `/v1/douban/photos/${id}/thumb`);
  if (!r?.ok) return new Response(null, { status: r?.status === 404 ? 404 : 502 });
  return new Response(await r.arrayBuffer(), { headers: { 'Content-Type': 'image/jpeg', 'Cache-Control': 'private, max-age=3600' } });
};
