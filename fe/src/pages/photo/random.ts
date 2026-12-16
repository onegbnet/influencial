import type { APIRoute } from 'astro';
import { flickrPhotos, instagramPosts } from '../../lib/ognb';
import { isMainlandChina } from '../../lib/region';

// 照片页大图下面的「随机影像」（components/MediaBar.astro）：随机去另一张照片的照片页，not 是现在这一张、不会抽回它。
// 从首页影像栏也在用的随机样本（60 张，边缘缓存 10 分钟）里挑，不为这个多去问 ognb；样本取不到就去影像栏目页。
// from=instagram：Instagram 的帖子页上点的，在 Instagram 的样本里挑（大陆访客看不到 Instagram，去影像栏目页）。
export const GET: APIRoute = async ({ locals, url }) => {
  const not = url.searchParams.get('not');
  let target: string | undefined;
  if (url.searchParams.get('from') === 'instagram') {
    if (!isMainlandChina(locals.runtime?.cf?.country)) {
      const pool = (await instagramPosts(locals.runtime, url.origin)).filter((p) => p.shortcode !== not);
      target = pool[Math.floor(Math.random() * pool.length)]?.shortcode;
    }
  } else {
    const pool = (await flickrPhotos(locals.runtime, url.origin)).filter((p) => p.id !== not);
    target = pool[Math.floor(Math.random() * pool.length)]?.id;
  }
  return new Response(null, { status: 302, headers: { Location: target ? `/photo/${target}` : '/media', 'Cache-Control': 'no-store' } });
};
