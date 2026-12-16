import type { APIRoute } from 'astro';
import { oneContext } from '../lib/backend';

// 词表 /ns（spec/README.md）：我们自己那些词的 JSON-LD 上下文，只在中枢上有（别的站回 404）。
// 正本在后端（be/app/vocab.py），经 /v1/vocab/context 取、边缘缓存。消息里一律内联同一份，不靠来这里取。
// 要 JSON-LD 的（Accept 里有 ld+json、activity+json）给 application/ld+json，浏览器给 application/json，直接显示、不下载。
export const GET: APIRoute = async ({ locals, request, url }) => {
  if (!locals.hub) return new Response(null, { status: 404 });
  const context = await oneContext(locals.runtime, url.origin);
  if (context === 'unavailable') return new Response(null, { status: 503, headers: { 'Retry-After': '60' } });
  if (context === 'missing') return new Response(null, { status: 404 });
  const ld = /application\/(?:ld|activity)\+json/.test(request.headers.get('Accept') ?? '');
  return new Response(JSON.stringify(context, null, 2) + '\n', {
    headers: {
      'Content-Type': `${ld ? 'application/ld+json' : 'application/json'}; charset=utf-8`,
      'Access-Control-Allow-Origin': '*',
      'Cache-Control': 'public, max-age=3600',
      Vary: 'Accept',
    },
  });
};
