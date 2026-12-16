import type { APIRoute } from 'astro';
import { legacyImageFile, imageSizeParam, mediaSource } from '../../lib/media';
import { flickrPhotoImage } from '../../lib/backend';
import { piwigoId } from '../../lib/redirects';

// 裸图：/image/{id} 和 /image/{id}/{尺寸}（所有者定的）——返回图片本身，不是页面；照片页是 /photo/{id}。
// 地址的写法跟旧站（IvyPress）一样，外面大量的旧链接直接可用：旧站认的尺寸别名照认，旧站的图床代理地址
// /image/{服务器号}/{照片号}_{secret}[_{尺寸}].jpg 301 到规范写法（见 lib/media.ts）。
// 按 id 的格式认数据源：Instagram 没有裸图。不写尺寸给照片的默认档（一般是 l，1024），最大到 k。
// 具体怎么取见 lib/backend.ts 的 flickrPhotoImage。别的数据源的图片代理在 /img/ 下。
export const GET: APIRoute = ({ params, request, locals }) => {
  const parts = (params.rest ?? '').split('/').filter(Boolean);
  const notFound = () => new Response(null, { status: 404 });
  if (parts.length < 1 || parts.length > 2) return notFound();
  const legacy = parts.length === 2 ? legacyImageFile(parts[0], parts[1]) : null;
  if (legacy) return new Response(null, { status: 301, headers: { Location: `/image/${legacy.id}/${legacy.size}` } });
  const [id, param] = parts;
  const size = param === undefined ? null : imageSizeParam(param);
  if (param !== undefined && !size) return notFound();
  const source = mediaSource(id);
  if (source !== 'flickr' && source !== 'piwigo') return notFound();
  const moved = source === 'flickr' ? piwigoId('photos', id) : null;
  if (moved) return new Response(null, { status: 302, headers: { Location: `/image/${moved}${param === undefined ? '' : `/${param}`}` } });
  return flickrPhotoImage(locals.runtime, request, id, size);
};
