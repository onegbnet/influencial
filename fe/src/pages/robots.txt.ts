import type { APIRoute } from 'astro';
import { robotsTxt } from '../lib/seo';

// robots.txt 按主机名给：预览站整站不让爬，正式站只挡后台和接口，见 lib/seo.ts。
export const GET: APIRoute = ({ url }) =>
  new Response(robotsTxt(url.hostname), { headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'public, max-age=3600' } });
