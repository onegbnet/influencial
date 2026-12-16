import type { APIRoute } from 'astro';
import { bilibiliImage } from '../../../../lib/ognb';

// B站封面的图片代理：/img/bilibili/{宽}/{图床文件名}，按 16:10 居中裁好，见 lib/ognb.ts 的 bilibiliCoverSrc。
export const GET: APIRoute = ({ params, request, locals }) =>
  bilibiliImage(locals.runtime, request.url, params.w ?? '', params.file ?? '');
