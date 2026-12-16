import type { APIRoute } from 'astro';
import { isMainlandChina } from '../../../lib/region';
import { commonsImage } from '../../../lib/backend';

// Wikimedia Commons 上传的图（缩略图）：/img/commons/{文件号}，见 lib/backend.ts 的 commonsImage。这一格仅供海外（所有者定的），大陆访客回 404。
export const GET: APIRoute = ({ params, request, locals }) => {
  if (isMainlandChina(locals.runtime?.cf?.country)) return new Response(null, { status: 404 });
  return commonsImage(locals.runtime, request.url, params.id ?? '');
};
