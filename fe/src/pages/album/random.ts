import type { APIRoute } from 'astro';
import { flickrAlbums } from '../../lib/backend';

// 相册页大图下面的「随机相册」（components/MediaBar.astro）：随机去另一本相册，not 是现在这一本、不会抽回它。
// 只在有封面（主照片公开）的相册里挑，免得跳到一本空的；相册列表取不到就去影像栏目页。
export const GET: APIRoute = async ({ locals, url }) => {
  const not = url.searchParams.get('not');
  const pool = (await flickrAlbums(locals.runtime, url.origin)).filter((a) => a.id !== not && a.primary && a.cover);
  const pick = pool[Math.floor(Math.random() * pool.length)];
  return new Response(null, { status: 302, headers: { Location: pick ? `/album/${pick.id}` : '/media', 'Cache-Control': 'no-store' } });
};
