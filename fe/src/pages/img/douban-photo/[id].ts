import type { APIRoute } from 'astro';
import { doubanPhoto } from '../../../lib/backend';

// 代表作品的配图：/img/douban-photo/{图片号}，见 lib/backend.ts 的 doubanPhoto。只给现在被某部作品选作配图的图。
export const GET: APIRoute = ({ params, request, locals }) => doubanPhoto(locals.runtime, request.url, params.id ?? '');
