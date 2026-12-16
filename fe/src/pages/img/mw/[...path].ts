import type { APIRoute } from 'astro';
import { inhouseImage } from '../../../lib/backend';

// 维基条目里的图（所有者维基上传的文件和它的缩略图）：/img/mw/{维基 images 目录下的路径}，见 lib/backend.ts 的 inhouseImage。
export const GET: APIRoute = ({ request, locals }) => inhouseImage(locals.runtime, request.url, 'mw');
