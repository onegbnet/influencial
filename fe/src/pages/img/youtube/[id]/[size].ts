import type { APIRoute } from 'astro';
import { youtubeImage } from '../../../../lib/ognb';

// YouTube 缩略图的图片代理：/img/youtube/{视频号}/{mq|maxres}，见 lib/ognb.ts 的 youtubeThumbSrc。
export const GET: APIRoute = ({ params, request, locals }) =>
  youtubeImage(locals.runtime, request.url, params.id ?? '', params.size ?? '');
