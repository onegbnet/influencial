import type { APIRoute } from 'astro';
import { isMainlandChina } from '../../../lib/region';
import { instagramImage } from '../../../lib/backend';

// Instagram 帖子的图：/img/instagram/{图号}，见 lib/backend.ts 的 instagramImage。大陆访客看不到 Instagram 的任何东西（所有者定的），回 404。
export const GET: APIRoute = ({ params, request, locals }) => {
  if (isMainlandChina(locals.runtime?.cf?.country)) return new Response(null, { status: 404 });
  return instagramImage(locals.runtime, request.url, params.id ?? '');
};
