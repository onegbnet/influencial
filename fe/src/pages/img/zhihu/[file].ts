import type { APIRoute } from 'astro';
import { zhihuImage } from '../../../lib/backend';

// 知乎视频封面的图片代理：/img/zhihu/{v2 文件}_720w.webp，见 lib/backend.ts 的 zhihuCoverSrc。
export const GET: APIRoute = ({ params, request, locals }) => zhihuImage(locals.runtime, request.url, params.file ?? '');
