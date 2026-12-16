import type { APIRoute } from 'astro';
import { doubanCover } from '../../../../lib/backend';

// 「作品」栏书封面的图片代理：/img/douban/{条目号}/{图床文件名}，见 lib/backend.ts 的 doubanCover。
export const GET: APIRoute = ({ params, request, locals }) =>
  doubanCover(locals.runtime, request.url, params.id ?? '', params.file ?? '');
