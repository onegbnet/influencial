import type { APIRoute } from 'astro';
import { inhouseImage } from '../../../lib/backend';

// 文章正文里的图（所有者 WordPress 上传的文件）：/img/wp/{上传目录下的路径}，见 lib/backend.ts 的 inhouseImage。
export const GET: APIRoute = ({ request, locals }) => inhouseImage(locals.runtime, request.url, 'wp');
