// 自己的视频文件 /clip/{照片号}.mp4：不是页面，就是视频本身（转码出来的网页版），照片页的播放器用。
import type { APIRoute } from 'astro';
import { piwigoClip } from '../../lib/backend';
import { mediaSource } from '../../lib/media';

export const prerender = false;

export const GET: APIRoute = async ({ params, request, locals }) => {
  const id = /^(\d+)\.mp4$/.exec(params.file ?? '')?.[1];
  if (!id || mediaSource(id) !== 'piwigo') return new Response(null, { status: 404 });
  return piwigoClip(locals.runtime, request, id);
};
