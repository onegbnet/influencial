import type { APIRoute } from 'astro';
import { mediaSource } from '../../../lib/media';
import { flickrStream, flickrBigImage, flickrImageSrc, flickrText, takenDate } from '../../../lib/backend';

// 照片页点大图打开的浮层（public/media-lightbox.js）要的：照片流里这一张和它前后各 50 张（lib/backend.ts 的 flickrStream），
// 每张只给浮层用得上的几样——大图的地址、srcset 和尺寸（跟照片页的大图同一套，没有大图就用 75 的方块）、去哪个照片页、拍摄日期、标题、
// 是不是视频、在整个照片流里排第几，外加照片流一共几张。浮层要打开时才来取，不拖慢照片页本身；/api/ 下 robots.txt 挡着，也不进访问统计。
export const GET: APIRoute = async ({ params, locals, url }) => {
  const reply = (status: number, body: unknown = null) => new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': status === 200 ? 'public, max-age=600' : 'no-store' },
  });
  const id = params.id ?? '';
  const source = mediaSource(id);
  if (source !== 'flickr' && source !== 'piwigo') return reply(404);
  const stream = await flickrStream(locals.runtime, url.origin, id);
  if (stream === 'missing') return reply(404);
  if (stream === 'unavailable') return reply(503);
  return reply(200, {
    total: stream.total,
    items: stream.items.map((p, i) => {
      const big = flickrBigImage(p.id, p.sizes);
      const title = flickrText(p.title);
      return {
        id: p.id,
        href: `/photo/${p.id}`,
        src: big?.src ?? flickrImageSrc(p, 'sq'),
        srcset: big?.srcset,
        width: big?.width ?? 75,
        height: big?.height ?? 75,
        alt: title,
        title,
        date: takenDate(p),
        video: p.media === 'video',
        pos: stream.start + i,
      };
    }),
  });
};
