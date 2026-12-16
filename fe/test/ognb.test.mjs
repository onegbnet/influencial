// 测 src/lib/ognb.ts：边缘缓存的几条路径、各平台的图片地址和图片代理、照片和视频的取数。不联网。首页的挑法在后端（be/test/test_home.py）。
// 用法（在 fe/ 下）：node --experimental-strip-types test/ognb.test.mjs
import { doubanWorks, doubanCoverSrc, doubanCover, flickrPhotos, flickrImageSrc, flickrBigImage, bigImageStyle, bigImageSizes, takenDate, flickrImage, flickrPhoto, flickrAlbum, flickrCoverSrc, flickrText, flickrPhotoImage, cleanWeibo, beijingDate, cleanSummary, pickVideo, pickedId, bilibiliCoverSrc, youtubeThumbSrc, bilibiliImage, youtubeImage, formatDuration, videoWork, zhihuCoverSrc, zhihuImage, wikiPath, inhouseImage, wordpressPost, wikiPage, instagramImage, instagramImageSrc, instagramBig, instagramTitle, instagramKind, instagramPost, wechatToId, doubanPhoto, instagramPosts } from '../src/lib/ognb.ts';
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };
function fakeCache() {
  const m = new Map();
  return { m, default: { match: async (req) => { const r = m.get(req.url); return r ? r.clone() : undefined; },
                         put: async (req, res) => { m.set(req.url, res.clone()); } } };
}
const pool = (tag) => JSON.stringify({ items: [{ id: 'answer:' + tag, title: tag }] });
let calls = 0, mode = 'ok', urls = [];
globalThis.fetch = async (url, opts) => {
  calls++; urls.push(url);
  if (opts.headers.Authorization !== 'Bearer t') throw new Error('bad auth header');
  if (mode === 'down') throw new TypeError('fetch failed');
  if (mode === '500') return new Response('x', { status: 500 });
  return new Response(pool('new' + calls), { status: 200 });
};
const rt = (caches, env = { OGNB_API_TOKEN: 't' }) => ({ env, caches, ctx: { waitUntil: (p) => p } });
const O = 'https://example.org';

let c = fakeCache();
let items = await instagramPosts(rt(c), O);
ok(items[0].id === 'answer:new1' && calls === 1 && c.m.size === 1, 'empty cache -> fetch and store');
items = await instagramPosts(rt(c), O);
ok(items[0].id === 'answer:new1' && calls === 1, 'fresh cache -> no fetch');

// 把缓存里的时间改成 11 分钟前
const key = [...c.m.keys()][0];
const old = c.m.get(key);
c.m.set(key, new Response(await old.text(), { headers: { 'x-edge-cache-fetched-at': String(Date.now() - 11 * 60 * 1000) } }));
mode = 'down';
items = await instagramPosts(rt(c), O);
ok(items[0].id === 'answer:new1' && calls === 2, 'stale cache + ognb down -> stale pool');
mode = '500';
items = await instagramPosts(rt(c), O);
ok(items[0].id === 'answer:new1' && calls === 3, 'stale cache + ognb 500 -> stale pool');
mode = 'ok';
items = await instagramPosts(rt(c), O);
ok(items[0].id === 'answer:new4' && calls === 4, 'stale cache + ognb ok -> new pool');
items = await instagramPosts(rt(c), O);
ok(items[0].id === 'answer:new4' && calls === 4, 'refreshed pool is fresh again');

mode = 'down';
ok((await instagramPosts(rt(fakeCache()), O)).length === 0, 'no cache + down -> empty');
const before = calls;
ok((await instagramPosts(rt(fakeCache(), {}), O)).length === 0 && calls === before, 'no token -> no fetch, empty');
mode = 'ok';
ok((await instagramPosts({ env: { OGNB_API_TOKEN: "t" } }, O)).length === 1, 'no cache API at all -> still works');
ok(!key.includes('t') || !key.includes('Bearer'), 'cache key has no token: ' + key);

// 微博清洗：链接卡片、地点签到整段去掉；话题和 @ 留文字；表情留 alt；截断的半截标签去掉；转义还原
ok(cleanWeibo('创业是重构。 <a data-url="http://t.cn/z8" href="http://t.cn/z8"><span class=\'url-icon\'><img src="x.png"></span><span class="surl-text">网页链接</span></a>') === '创业是重构。',
   'weibo: link card removed');
ok(cleanWeibo('在这里 <a href="/p/1"><span class="url-icon"><img src="loc.png"></span><span class="surl-text">上海·中山公园</span></a>') === '在这里',
   'weibo: location check-in removed');
ok(cleanWeibo('转发了<a href="//weibo.com/x" title="博文视点">博文视点<img class="approve_co" src="t.gif" title="新浪认证"></a>的微博：<a href="//huati.weibo.com/k/x">#好书推荐#</a>')
   === '转发了博文视点的微博：#好书推荐#', 'weibo: @mention with badge and hashtag keep their text');
ok(cleanWeibo('我<span class="url-icon"><img alt=[心] src="x.png" /></span>上海。') === '我❤️上海。'
   && cleanWeibo("好<img alt='[吃惊]' src='y'>的") === '好😲的', 'weibo: emoticons become emoji, quoted alt or not');
ok(cleanWeibo('哈<img alt="[没见过的表情]" src="z">哈') === '哈哈', 'weibo: unknown emoticon dropped, not shown as [xx]');
ok(cleanWeibo('我想 ...<a href="/status/I6gmsDwG5">全文</a>') === '我想 ...', 'weibo: trailing 全文 link dropped');
ok(cleanWeibo('第一行<br />第二行 &ldquo;引号&rdquo;&mdash;&hellip; &#x1F600; &amp;') === '第一行 第二行 “引号”—… 😀 &', 'weibo: br and entities');
ok(cleanWeibo('长微博正文…… <img style=\'w') === '长微博正文……' && cleanWeibo('看这里 <a data-url="http://t.cn/x" href="h">网页链') === '看这里',
   'weibo: truncated tail tag / unclosed card dropped');
ok(cleanWeibo('(x-35)&lt;x，又 x&gt;=0') === '(x-35)<x，又 x>=0', 'weibo: &lt; &gt; in text come back as < >');
ok(beijingDate('2026-10-17T16:30:00Z') === '2026-10-18' && beijingDate('2026-10-17T15:59:59Z') === '2026-10-17', 'beijing date');
ok(cleanSummary('一个说[图片]  另一个 [公式]说\n完') === '一个说 另一个 说 完', 'clean summary');

// 豆瓣作品和封面图片代理
{
  const seen = [];
  let reply = () => new Response(JSON.stringify({ items: [{ id: '1', title: 't', year: '2025', url: 'u', cover: 's9.jpg', cover_width: 540, cover_height: 783 }] }));
  globalThis.fetch = async (url, opts) => {
    seen.push(url);
    if (opts.headers.Authorization !== 'Bearer t') throw new Error('bad auth header');
    return reply(url);
  };
  const c = fakeCache();
  const w = await doubanWorks(rt(c), O);
  ok(w.length === 1 && seen[0] === 'https://api.example.org/v1/douban/works', 'douban works path: ' + seen[0]);
  ok(doubanCoverSrc(w[0]) === '/img/douban/1/s9.jpg' && doubanCoverSrc({ ...w[0], cover: null }) === null, 'cover src');

  seen.length = 0;
  for (const [id, file] of [['1x', 's9.jpg'], ['1', '../x'], ['1', 's9.png'], ['1', 'https:']]) {
    const r = await doubanCover(rt(c), `${O}/img/douban/${id}/${file}`, id, file);
    ok(r.status === 404, `cover rejects ${id}/${file}`);
  }
  ok(seen.length === 0, 'rejected cover paths never reach ognb');

  const jpeg = new Uint8Array([0xff, 0xd8, 1, 2, 3]);
  reply = () => new Response(jpeg, { headers: { 'Content-Type': 'image/jpeg' } });
  let r = await doubanCover(rt(c), `${O}/img/douban/1/s9.jpg?x=1`, '1', 's9.jpg');
  const body = new Uint8Array(await r.arrayBuffer());
  ok(r.status === 200 && r.headers.get('Content-Type') === 'image/jpeg' && body.length === 5
     && /max-age=31536000/.test(r.headers.get('Cache-Control')), 'cover from ognb');
  ok(seen[0] === 'https://api.example.org/v1/douban/covers/1/s9.jpg' && c.m.has(`${O}/img/douban/1/s9.jpg`), 'cover fetched and cached without query: ' + seen[0]);
  r = await doubanCover(rt(c), `${O}/img/douban/1/s9.jpg`, '1', 's9.jpg');
  r.headers.set('X-Test', '1');
  ok(r.status === 200 && seen.length === 1 && (await r.arrayBuffer()).byteLength === 5, 'cover from edge cache, headers writable');

  reply = () => new Response('{"error":"not_found"}', { status: 404 });
  ok((await doubanCover(rt(fakeCache()), `${O}/img/douban/2/s8.jpg`, '2', 's8.jpg')).status === 404, 'ognb 404 -> 404');
  reply = () => { throw new TypeError('fetch failed'); };
  ok((await doubanCover(rt(fakeCache()), `${O}/img/douban/2/s8.jpg`, '2', 's8.jpg')).status === 502, 'ognb down -> 502');
  ok((await doubanCover(rt(fakeCache(), {}), `${O}/img/douban/2/s8.jpg`, '2', 's8.jpg')).status === 502, 'no token -> 502');
}
// Flickr：取样本、图片地址、拍摄日期、图片代理
{
  const seen = [];
  let reply = () => new Response(JSON.stringify({ items: [{ id: '500000000', title: 't', description: '', media: 'photo', date_taken: '2024-05-03 14:22:10', uploaded_at: '2024-05-04T00:00:00Z', updated_at: '2024-05-04T00:00:00Z', tags: [], url: 'u',
    sizes: { m: { url: 'https://live.staticflickr.com/65535/500000000_abc_m.jpg', width: 240, height: 160 }, z: { url: 'https://live.staticflickr.com/65535/500000000_abc_z.jpg', width: 640, height: 427 } } }] }));
  globalThis.fetch = async (url, opts) => { seen.push(url); if (opts.headers.Authorization !== 'Bearer t') throw new Error('bad auth header'); return url.includes('/v1/piwigo/') ? new Response('{"items":[]}') : reply(url); };
  const p = (await flickrPhotos(rt(fakeCache()), O))[0];
  ok(seen[0] === 'https://api.example.org/v1/piwigo/random?n=60' && seen[1] === 'https://api.example.org/v1/flickr/random?n=60' && p.id === '500000000', 'piwigo first, flickr while it is empty: ' + seen.join(' '));
  ok(flickrImageSrc(p, 'z') === '/image/500000000/z' && flickrImageSrc(p, 'o') === null, 'image src is the bare image /image/{id}/{size}, missing size -> null');
  ok(flickrImageSrc({ ...p, sizes: { z: { url: 'https://evil.example/65535/1_a_z.jpg', width: 1, height: 1 } } }, 'z') === null
     && flickrImageSrc({ ...p, sizes: { z: { url: 'https://live.staticflickr.com/x/../1_a_z.jpg', width: 1, height: 1 } } }, 'z') === null, 'only flickr host, only sane paths');
  ok(takenDate(p) === '2024-05-03' && takenDate({ ...p, date_taken: '' }) === '2024-05-04T00:00:00Z' && takenDate({ ...p, date_taken: '2024-05-03T06:22:10Z' }) === '2024-05-03T06:22:10Z', 'taken date; instants and the upload-time fallback are passed through for the browser to localise');

  seen.length = 0;
  const jpeg = new Uint8Array([0xff, 0xd8, 9, 9]);
  globalThis.fetch = async (url) => { seen.push(url); return reply(url); };
  reply = () => new Response(jpeg, { headers: { 'Content-Type': 'image/jpeg' } });
  const c = fakeCache();
  for (const path of ['65535/500000000_abc_z.jpg?x', '65535/500000000_abc_z.svg', '../../etc', '65535/500000000_ABC_z.jpg', 'a/b.jpg']) {
    ok((await flickrImage(rt(c), O, path)).status === 404, `flickr image rejects ${path}`);
  }
  ok(seen.length === 0, 'rejected paths never reach flickr');
  let r = await flickrImage(rt(c), O, '65535/500000000_abc_z.jpg');
  ok(r.status === 200 && r.headers.get('Content-Type') === 'image/jpeg' && (await r.arrayBuffer()).byteLength === 4
     && /max-age=31536000/.test(r.headers.get('Cache-Control')), 'image fetched from flickr');
  ok(seen[0] === 'https://live.staticflickr.com/65535/500000000_abc_z.jpg' && c.m.has(`${O}/img/flickr/65535/500000000_abc_z.jpg`), 'fetched from the flickr host, cached without query: ' + seen[0]);
  r = await flickrImage(rt(c), O, '65535/500000000_abc_z.jpg');
  ok(r.status === 200 && seen.length === 1, 'image from edge cache');
  reply = () => new Response('<html>', { status: 200, headers: { 'Content-Type': 'text/html' } });
  ok((await flickrImage(rt(fakeCache()), O, '1/2_a_z.jpg')).status === 502, 'non-image reply -> 502');
  reply = () => new Response('', { status: 404 });
  ok((await flickrImage(rt(fakeCache()), O, '1/2_a_z.jpg')).status === 404, 'flickr 404 -> 404');
  reply = () => { throw new TypeError('fetch failed'); };
  ok((await flickrImage(rt(fakeCache()), O, '1/2_a_z.jpg')).status === 502, 'flickr down -> 502');
}
// 照片页、相册页取单条：有就给对象；ognb 说没有回 'missing'（也缓存）；连不上又没缓存回 'unavailable'，有旧的就用旧的
{
  const seen = [];
  let reply = () => new Response(JSON.stringify({ id: '500000000', title: 't', gone: false, albums: [] }));
  globalThis.fetch = async (url, opts) => { seen.push(url); if (opts.headers.Authorization !== 'Bearer t') throw new Error('bad auth header'); return reply(url); };
  const c = fakeCache();
  const p = await flickrPhoto(rt(c), O, '500000000');
  ok(p.id === '500000000' && seen[0] === 'https://api.example.org/v1/flickr/photos/500000000' && c.m.has(`${O}/__ognb-cache/flickr-photo/500000000`), 'photo fetched and cached: ' + seen[0]);
  ok((await flickrPhoto(rt(c), O, '500000000')).id === '500000000' && seen.length === 1, 'photo from cache');
  reply = () => new Response('{"error":"not_found"}', { status: 404 });
  const c2 = fakeCache();
  ok(await flickrPhoto(rt(c2), O, '1') === 'missing' && c2.m.size === 1, 'ognb 404 -> missing, and remembered');
  ok(await flickrPhoto(rt(c2), O, '1') === 'missing' && seen.length === 2, 'missing served from cache, no second request');
  reply = () => { throw new TypeError('fetch failed'); };
  ok(await flickrPhoto(rt(fakeCache()), O, '2') === 'unavailable', 'ognb down, nothing cached -> unavailable');
  // 相册不分页：ognb 一次最多给 500 张，多的接着往后取、接成一本；哪一段够不着整本就是 unavailable
  reply = (url) => {
    const offset = Number(new URL(url).searchParams.get('offset'));
    const photos = Array.from({ length: offset < 1000 ? 500 : 3 }, (_, i) => ({ id: String(offset + i) }));
    return new Response(JSON.stringify({ id: '7', title: 'a', photos, total: 1003, next_offset: offset < 1000 ? offset + 500 : null }));
  };
  seen.length = 0;
  const whole = await flickrAlbum(rt(fakeCache()), O, '721500000');
  ok(seen.join() === ['0', '500', '1000'].map((o) => `https://api.example.org/v1/flickr/albums/721500000?limit=500&offset=${o}`).join()
     && whole.photos.length === 1003 && whole.photos[1002].id === '1002' && whole.next_offset === null,
     'album fetched whole in chunks of 500: ' + seen.join(' '));
  const c3 = fakeCache();
  await flickrAlbum(rt(c3), O, '721500000');
  const before = seen.length;
  reply = (url) => { if (url.endsWith('offset=0')) throw new TypeError('fetch failed'); return new Response('{}'); };
  ok((await flickrAlbum(rt(c3), O, '721500000')).photos.length === 1003 && seen.length === before, 'album chunks served from cache');
  reply = (url) => url.endsWith('offset=0')
    ? new Response(JSON.stringify({ id: '7', title: 'a', photos: [], total: 600, next_offset: 500 }))
    : (() => { throw new TypeError('fetch failed'); })();
  ok(await flickrAlbum(rt(fakeCache()), O, '7') === 'unavailable', 'a chunk unreachable -> the whole album is unavailable');
  const cov = { z: { url: 'https://live.staticflickr.com/1/2_ab_z.jpg', width: 1, height: 1 } };
  const sizes = {
    sq: { url: 'https://live.staticflickr.com/1/2_ab_s.jpg', width: 75, height: 75 },
    n: { url: 'https://live.staticflickr.com/1/2_ab_n.jpg', width: 320, height: 213 },
    z: { url: 'https://live.staticflickr.com/1/2_ab_z.jpg', width: 640, height: 427 },
    l: { url: 'https://live.staticflickr.com/1/2_ab_b.jpg', width: 1024, height: 683 },
    k: { url: 'https://live.staticflickr.com/1/2_cd_k.jpg', width: 2048, height: 1365 },
    o: { url: 'https://live.staticflickr.com/1/2_ef_o.jpg', width: 6000, height: 4000 } };
  const big = flickrBigImage('2', sizes);
  ok(big.src === '/image/2' && big.srcset === '/image/2/n 320w, /image/2/z 640w, /image/2/l 1024w' && big.width === 1024 && big.height === 683,
     'big image: canonical src, srcset from 320 up to the default l (not h, k) with real widths: ' + JSON.stringify(big));
  ok(bigImageStyle(big) === '--r: 1.4993; --w: 1024px' && bigImageSizes(big, '90vh') === 'min(calc(100vw - 2.5rem), calc((90vh) * 1.4993), 1024px)'
     && bigImageSizes(big, '90vh - 10rem').includes('calc((90vh - 10rem) * 1.4993)'),
     'big image style and sizes agree: ' + bigImageSizes(big, '90vh'));
  ok(flickrBigImage('2', { o: sizes.o }) === null && flickrBigImage('2', { z: { url: 'https://example.com/x.jpg', width: 1, height: 1 } }) === null,
     'no usable size (only original, or not on the flickr host) -> no big image');
  ok(flickrCoverSrc({ primary: '2', cover: cov }, 'z') === '/image/2/z' && flickrCoverSrc({ primary: '2', cover: cov }, 'm') === null
     && flickrCoverSrc({ primary: null, cover: null }, 'z') === null, 'album cover is the bare image of its primary photo');
  ok(flickrText('第一行<br>第二行<p>段落</p>  <a href="x">链接</a> &amp; &#21592;') === '第一行\n第二行段落\n\n链接 & 员', 'flickr text keeps line breaks, strips tags, decodes entities: ' + JSON.stringify(flickrText('第一行<br>第二行<p>段落</p>  <a href="x">链接</a> &amp; &#21592;')));
}
// 裸图 /image/{id}、/image/{id}/{尺寸}：按照片号查出这一档的图床地址，走图片代理；缓存按图床地址存，跟 /img/flickr/… 共用
{
  const seen = [];
  const photo = { id: '500000000', title: 't', gone: false, albums: [], sizes: {
    z: { url: 'https://live.staticflickr.com/65535/500000000_abc_z.jpg', width: 640, height: 427 },
    l: { url: 'https://live.staticflickr.com/65535/500000000_abc_b.jpg', width: 1024, height: 683 },
    k: { url: 'https://live.staticflickr.com/65535/500000000_fed_k.jpg', width: 2048, height: 1365 },
    o: { url: 'https://live.staticflickr.com/65535/500000000_0ab_o.jpg', width: 6000, height: 4000 } } };
  let ognb = () => new Response(JSON.stringify(photo));
  globalThis.fetch = async (url) => {
    seen.push(url);
    if (url.startsWith('https://api.example.org/')) return ognb();
    return new Response(new Uint8Array([0xff, 0xd8, url.length % 256]), { headers: { 'Content-Type': 'image/jpeg' } });
  };
  const c = fakeCache();
  const req = (path, h = {}) => new Request(O + path, { headers: h });
  let r = await flickrPhotoImage(rt(c), req('/image/500000000'), '500000000', null);
  ok(r.status === 200 && r.headers.get('Content-Type') === 'image/jpeg' && r.headers.get('Cache-Control') === 'public, max-age=86400'
     && seen.includes('https://live.staticflickr.com/65535/500000000_abc_b.jpg') && c.m.has(`${O}/img/flickr/65535/500000000_abc_b.jpg`),
     'default -> l (not k, not o), cached under the flickr path, browsers keep it a day: ' + JSON.stringify(seen));
  seen.length = 0;
  r = await flickrPhotoImage(rt(c), req('/image/500000000/z'), '500000000', 'z');
  ok(r.status === 200 && seen.at(-1) === 'https://live.staticflickr.com/65535/500000000_abc_z.jpg', 'asked size');
  seen.length = 0;
  r = await flickrPhotoImage(rt(c), req('/image/500000000'), '500000000', null);
  ok(r.status === 200 && seen.length === 0, 'second time: photo json and image both from the edge cache');
  ok(r.headers.get('ETag') === '"500000000_abc_b"' && r.headers.get('Link') === null, 'ETag is the flickr file name; default url carries no canonical link');
  r = await flickrPhotoImage(rt(c), req('/image/500000000', { 'If-None-Match': '"500000000_abc_b"' }), '500000000', null);
  ok(r.status === 304 && r.headers.get('ETag') === '"500000000_abc_b"' && seen.length === 0, 'If-None-Match -> 304, nothing fetched');
  r = await flickrPhotoImage(rt(c), req('/image/500000000/l'), '500000000', 'l');
  ok(r.status === 200 && r.headers.get('Link') === `<${O}/image/500000000>; rel="canonical"`, 'explicit size equal to the default points canonical to /img/{id}');
  r = await flickrPhotoImage(rt(c), req('/image/500000000/k'), '500000000', 'k');
  ok(r.status === 200 && r.headers.get('ETag') === '"500000000_fed_k"' && r.headers.get('Link') === null, 'k still served when asked for explicitly');
  r = await flickrPhotoImage(rt(c), req('/image/500000000/z'), '500000000', 'z');
  ok(r.headers.get('Link') === null && r.headers.get('ETag') === '"500000000_abc_z"', 'other sizes are their own image');
  ok((await flickrPhotoImage(rt(c), req('/image/500000000/h'), '500000000', 'h')).status === 404, 'size the photo does not have -> 404');
  ognb = () => new Response(JSON.stringify({ ...photo, id: '500000001', gone: true }));
  ok((await flickrPhotoImage(rt(fakeCache()), req('/image/500000001'), '500000001', null)).status === 404, 'gone photo -> 404');
  ognb = () => new Response('{"error":"not_found"}', { status: 404 });
  ok((await flickrPhotoImage(rt(fakeCache()), req('/image/500000002'), '500000002', null)).status === 404, 'not in the table -> 404');
  ognb = () => { throw new TypeError('fetch failed'); };
  ok((await flickrPhotoImage(rt(fakeCache()), req('/image/500000003'), '500000003', null)).status === 503, 'ognb down, nothing cached -> 503');
}
// 图床不给大的那档（429）：往小一档退，给得出图；429 记一阵，这期间不再去问；退下来的浏览器只缓存一小时
{
  const seen = [];
  const photo = { id: '600000000', title: 't', gone: false, albums: [], sizes: {
    z: { url: 'https://live.staticflickr.com/65535/600000000_abc_z.jpg', width: 640, height: 427 },
    l: { url: 'https://live.staticflickr.com/65535/600000000_abc_b.jpg', width: 1024, height: 683 },
    k: { url: 'https://live.staticflickr.com/65535/600000000_fed_k.jpg', width: 2048, height: 1365 } } };
  let blocked = (url) => url.endsWith('_k.jpg');
  globalThis.fetch = async (url) => {
    seen.push(url);
    if (url.startsWith('https://api.example.org/')) return new Response(JSON.stringify(photo));
    if (blocked(url)) return new Response('<html>slow down</html>', { status: 429, headers: { 'Content-Type': 'text/html' } });
    return new Response(new Uint8Array([0xff, 0xd8]), { headers: { 'Content-Type': 'image/jpeg' } });
  };
  const c = fakeCache();
  const req = (path, h = {}) => new Request(O + path, { headers: h });
  let r = await flickrPhotoImage(rt(c), req('/image/600000000'), '600000000', null);
  ok(r.status === 200 && r.headers.get('ETag') === '"600000000_abc_b"' && r.headers.get('Cache-Control') === 'public, max-age=86400'
     && !seen.some((u) => u.endsWith('_k.jpg')), 'default l never touches k');
  seen.length = 0;
  r = await flickrPhotoImage(rt(c), req('/image/600000000/k'), '600000000', 'k');
  ok(r.status === 200 && r.headers.get('ETag') === '"600000000_abc_b"' && r.headers.get('Cache-Control') === 'public, max-age=3600'
     && seen.join() === 'https://live.staticflickr.com/65535/600000000_fed_k.jpg',
     'k blocked (429) -> falls back to l (already in the edge cache), short browser cache, ETag of the file served: ' + JSON.stringify(seen));
  seen.length = 0;
  r = await flickrPhotoImage(rt(c), req('/image/600000000/k'), '600000000', 'k');
  ok(r.status === 200 && r.headers.get('ETag') === '"600000000_abc_b"' && seen.length === 0, '429 remembered: no second request to flickr, l from the edge cache');
  r = await flickrPhotoImage(rt(c), req('/image/600000000/k', { 'If-None-Match': '"600000000_abc_b"' }), '600000000', 'k');
  ok(r.status === 304 && r.headers.get('ETag') === '"600000000_abc_b"', 'If-None-Match on the fallback -> 304');
  c.m.delete(`${O}/img/flickr-429/65535/600000000_fed_k.jpg`);
  blocked = () => false;
  seen.length = 0;
  r = await flickrPhotoImage(rt(c), req('/image/600000000/k'), '600000000', 'k');
  ok(r.status === 200 && r.headers.get('ETag') === '"600000000_fed_k"' && r.headers.get('Cache-Control') === 'public, max-age=86400',
     'flickr lets k through again -> k, normal cache');
  blocked = () => true;
  ok((await flickrPhotoImage(rt(fakeCache()), req('/image/600000000/k'), '600000000', 'k')).status === 502, 'every size blocked -> 502');
  blocked = (url) => url.endsWith('_k.jpg');
  globalThis.fetch = async (url) => url.startsWith('https://api.example.org/') ? new Response(JSON.stringify(photo))
    : new Response('gone', { status: url.endsWith('_k.jpg') ? 404 : 200, headers: { 'Content-Type': 'image/jpeg' } });
  ok((await flickrPhotoImage(rt(fakeCache()), req('/image/600000000/k'), '600000000', 'k')).status === 404, 'flickr says the file is gone (404) -> 404, no fallback');
}
// 视频：B站和 YouTube 配了对的按地区挑一份；封面、缩略图经本站代理；时长
{
  const b = { bvid: 'BV1aaaaaaaaa', title: 'b', cover: 'https://i1.hdslb.com/bfs/archive/7fff4fa0c7bff9cbb6d786781bfe325dbaf7c64f.png', published_at: '2024-03-19T00:00:00Z', duration: 61 };
  const y = { id: 'dQw4w9WgXcQ', title: 'y', thumbnail: 'https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg', published_at: '2024-03-19T00:00:00Z', duration: 61 };
  const both = { bilibili: b, youtube: y };
  ok(pickVideo(both, true).platform === 'bilibili' && pickVideo(both, false).platform === 'youtube', 'paired: mainland -> bilibili, elsewhere -> youtube');
  ok(pickVideo({ bilibili: b, youtube: null }, false).platform === 'bilibili' && pickVideo({ bilibili: null, youtube: y }, true) === null
     && pickVideo({ bilibili: null, youtube: y }, false).platform === 'youtube', 'bilibili-only for everyone, youtube-only hidden in mainland');
  ok(pickVideo({ bilibili: b, youtube: { ...y, gone: true } }, false).platform === 'bilibili'
     && pickVideo({ bilibili: { ...b, gone: true }, youtube: null }, true) === null, 'a gone copy counts as missing');
  ok(pickedId(pickVideo(both, true)) === 'BV1aaaaaaaaa' && pickedId(pickVideo(both, false)) === 'dQw4w9WgXcQ', 'picked id per platform');
  ok(bilibiliCoverSrc(b.cover, 640) === '/img/bilibili/640/7fff4fa0c7bff9cbb6d786781bfe325dbaf7c64f.png'
     && bilibiliCoverSrc('https://evil.example/bfs/archive/7fff4fa0c7bff9cbb6d786781bfe325dbaf7c64f.png', 640) === null
, 'bilibili cover via the proxy, only hdslb archive files');
  const zh = 'v2-0123456789abcdef0123456789abcdef';
  ok(zhihuCoverSrc(`https://pic1.zhimg.com/${zh}_r.jpg`) === `/img/zhihu/${zh}_720w.webp`
     && zhihuCoverSrc(`https://picx.zhimg.com/80/${zh}_720w.jpg?source=2c26e567`) === `/img/zhihu/${zh}_720w.webp`
     && zhihuCoverSrc(`http://pic1.zhimg.com/${zh}.jpg`) === null && zhihuCoverSrc(`https://evil.example/${zh}.jpg`) === null
     && zhihuCoverSrc('https://pic1.zhimg.com/../x.jpg') === null, 'zhihu cover: 720w webp of the zhimg v2 file via the proxy');
  ok(youtubeThumbSrc('dQw4w9WgXcQ', 'mq') === '/img/youtube/dQw4w9WgXcQ/mq' && youtubeThumbSrc('bad', 'mq') === null, 'youtube thumbnail via the proxy');
  ok(formatDuration(3723) === '1:02:03' && formatDuration(61) === '1:01' && formatDuration(5) === '0:05', 'duration formatting');
  const seen = [];
  globalThis.fetch = async (url, opts) => { seen.push([url, opts?.referrerPolicy]); return new Response(new Uint8Array([1]), { headers: { 'Content-Type': 'image/webp' } }); };
  let r = await bilibiliImage(rt(fakeCache()), O + '/img/bilibili/640/7fff4fa0c7bff9cbb6d786781bfe325dbaf7c64f.png', '640', '7fff4fa0c7bff9cbb6d786781bfe325dbaf7c64f.png');
  ok(r.status === 200 && seen[0][0] === 'https://i0.hdslb.com/bfs/archive/7fff4fa0c7bff9cbb6d786781bfe325dbaf7c64f.png@640w_400h_1c.webp' && seen[0][1] === 'no-referrer',
     'bilibili cover proxied: 16:10 crop at the asked width, no referrer: ' + seen[0][0]);
  ok((await bilibiliImage(rt(fakeCache()), O + '/x', '641', '7fff4fa0c7bff9cbb6d786781bfe325dbaf7c64f.png')).status === 404
     && (await bilibiliImage(rt(fakeCache()), O + '/x', '640', '../a.png')).status === 404 && seen.length === 1, 'odd width or file -> 404, nothing fetched');
  r = await youtubeImage(rt(fakeCache()), O + '/img/youtube/dQw4w9WgXcQ/maxres', 'dQw4w9WgXcQ', 'maxres');
  ok(r.status === 200 && seen[1][0] === 'https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg'
     && (await youtubeImage(rt(fakeCache()), O + '/x', 'dQw4w9WgXcQ', 'hq')).status === 404, 'youtube thumbnail proxied, only mq/maxres');
  r = await zhihuImage(rt(fakeCache()), O + `/img/zhihu/${zh}_720w.webp`, `${zh}_720w.webp`);
  ok(r.status === 200 && seen[2][0] === `https://pic1.zhimg.com/${zh}_720w.webp` && seen[2][1] === 'no-referrer'
     && (await zhihuImage(rt(fakeCache()), O + '/x', `${zh}_r.jpg`)).status === 404
     && (await zhihuImage(rt(fakeCache()), O + '/x', '../etc/passwd.jpg')).status === 404 && seen.length === 3, 'zhihu cover proxied from zhimg, other files -> 404');
  globalThis.fetch = async () => new Response('nope', { status: 404, headers: { 'Content-Type': 'text/html' } });
  ok((await youtubeImage(rt(fakeCache()), O + '/img/youtube/dQw4w9WgXcQ/maxres', 'dQw4w9WgXcQ', 'maxres')).status === 404, 'upstream 404 -> 404');
  const asked = [];
  globalThis.fetch = async (url) => { asked.push(url); return new Response(JSON.stringify(both)); };
  const one = await videoWork(rt(fakeCache()), O, 'BV1aaaaaaaaa');
  ok(one.bilibili.bvid === 'BV1aaaaaaaaa' && asked.join() === 'https://api.example.org/v1/videos/BV1aaaaaaaaa', 'single video fetched from ognb: ' + asked.join(' '));
}

{
  const { validateAndDecodePathname } = await import('../node_modules/astro/dist/core/util/pathname.js');
  const paths = ['C++示例', 'Effective Modern C++', '但以理书-3:18', 'a/b,c;d@e$f&g=h', '论语'].map(wikiPath);
  ok(paths.join(' ') === '/wiki/C++%E7%A4%BA%E4%BE%8B /wiki/Effective_Modern_C++ /wiki/%E4%BD%86%E4%BB%A5%E7%90%86%E4%B9%A6-3:18 /wiki/a/b,c;d@e$f&g=h /wiki/%E8%AE%BA%E8%AF%AD'
     && wikiPath('a?b#c') === '/wiki/a%3Fb%23c', 'wiki path: spaces to underscores, same safe characters as ognb: ' + paths.join(' '));
  ok(paths.every((p) => { try { validateAndDecodePathname(p); return true; } catch { return false; } }), 'wiki paths pass Astro\'s pathname check');
}

// 文章、条目：按地址取，ognb 说没有是 missing
{
  const asked = [];
  globalThis.fetch = async (url) => { asked.push(url); return url.endsWith('/404') || url.includes('%E6%B2%A1') ? new Response('{}', { status: 404 }) : new Response(JSON.stringify({ title: 't', html: '<p>x</p>' })); };
  ok((await wordpressPost(rt(fakeCache()), O, 'diary', '11650')).html === '<p>x</p>' && asked.at(-1) === 'https://api.example.org/v1/wordpress/posts/diary/11650'
     && (await wordpressPost(rt(fakeCache()), O, 'diary', '404')) === 'missing', 'wordpress post fetched; 404 -> missing');
  ok((await wikiPage(rt(fakeCache()), O, '没有')) === 'missing' && (await wikiPage(rt(fakeCache()), O, 'C++ 示例')).title === 't'
     && asked.at(-1) === 'https://api.example.org/v1/mediawiki/pages/C%2B%2B%20%E7%A4%BA%E4%BE%8B', 'wiki page fetched with the title encoded: ' + asked.at(-1));
}

// 正文里的图：只认上传目录、维基 images 目录的样子，原样把编码过的路径交给 ognb；只带图片出去
{
  const asked = [];
  globalThis.fetch = async (url) => {
    asked.push(url);
    if (url.includes('html')) return new Response('<html>', { headers: { 'Content-Type': 'text/html' } });
    if (url.includes('missing')) return new Response('{}', { status: 404 });
    return new Response('PNG', { headers: { 'Content-Type': 'image/png', 'X-Secret': 'x' } });
  };
  const img = (path, kind) => inhouseImage(rt(fakeCache()), `${O}${path}?x=1`, kind);
  let r = await img('/img/wp/sites/3/2022/11/a.jpg', 'wp');
  ok(r.status === 200 && r.headers.get('Content-Type') === 'image/png' && !r.headers.get('X-Secret') && /max-age=86400/.test(r.headers.get('Cache-Control'))
     && asked.at(-1) === 'https://api.example.org/v1/wordpress/uploads/sites/3/2022/11/a.jpg', 'wp upload proxied, one day at the edge');
  r = await img('/img/mw/thumb/e/e1/%E4%B8%AD%E6%96%87.png/300px-%E4%B8%AD%E6%96%87.png', 'mw');
  ok(r.status === 200 && asked.at(-1) === 'https://api.example.org/v1/mediawiki/images/thumb/e/e1/%E4%B8%AD%E6%96%87.png/300px-%E4%B8%AD%E6%96%87.png', 'wiki thumb proxied, path kept encoded');
  const n = asked.length;
  const bad = await Promise.all([img('/img/wp/../secrets/x.jpg', 'wp'), img('/img/wp/sites/3/x.jpg', 'wp'), img('/img/mw/9/9a/%2E%2E/x', 'mw'),
                                 img('/img/mw/9/9a/a/b/c', 'mw'), img('/img/mw/%E0%A4%A', 'mw')]);
  ok(bad.every((x) => x.status === 404) && asked.length === n, 'paths of other shapes 404 without asking ognb');
  ok((await img('/img/wp/2010/07/missing.png', 'wp')).status === 404 && (await img('/img/wp/2010/07/html.png', 'wp')).status === 502, 'ognb 404 -> 404; not an image -> 502');
}

// Instagram：图的本站地址和大图、标题、图片代理
{
  const img = (o = {}) => ({ id: '17900000000000001', media: 'photo', available: true, width: 1080, height: 1350, ...o });
  ok(instagramImageSrc(img()) === '/img/instagram/17900000000000001' && instagramImageSrc(img({ available: false })) === null, 'instagram image src; not downloaded -> none');
  const big = instagramBig(img());
  ok(big.src === '/img/instagram/17900000000000001' && big.srcset === '' && big.width === 1080 && big.height === 1350
     && instagramBig(img({ width: null, height: null })).width === 1080 && instagramBig(img({ available: false })) === null, 'instagram big image (unknown size -> square)');
  ok(instagramTitle({ caption: '\n\n  第一行  \n第二行', media: 'photo' }) === '第一行' && instagramTitle({ caption: '', media: 'video' }) === '视频'
     && instagramTitle({ caption: '  ', media: 'carousel' }) === '组图' && instagramTitle({ caption: 'a'.repeat(70), media: 'photo' }) === 'a'.repeat(60) + '…'
     && instagramTitle({ caption: '一'.repeat(60), media: 'photo' }) === '一'.repeat(60), 'instagram title: first non-empty line, 60 chars, by type when empty');

  ok(instagramKind({ media: 'photo' }) === 'single' && instagramKind({ media: 'carousel' }) === 'carousel' && instagramKind({ media: 'video' }) === 'video', 'instagram kinds: single / carousel / video');
  ok(instagramTitle({ caption: '', media: 'video' }) === '视频' && instagramTitle({ caption: '', media: 'photo' }) === '单图', 'instagram title by kind when no caption');

  const c = fakeCache();
  const seen = [];
  let reply;
  globalThis.fetch = async (u) => { seen.push(String(u)); return reply(); };
  for (const id of ['', 'abc', '1', '17900000000000001/x', '../x']) {
    ok((await instagramImage(rt(c), `${O}/img/instagram/${id}`, id)).status === 404, `instagram image rejects "${id}"`);
  }
  ok(seen.length === 0, 'rejected instagram ids never reach ognb');
  reply = () => new Response(new Uint8Array([0x89, 0x50, 1]), { headers: { 'Content-Type': 'image/png', 'X-Secret': 'x' } });
  let r = await instagramImage(rt(c), `${O}/img/instagram/17900000000000001?x=1`, '17900000000000001');
  ok(r.status === 200 && r.headers.get('Content-Type') === 'image/png' && !r.headers.get('X-Secret') && /max-age=2592000/.test(r.headers.get('Cache-Control'))
     && seen[0] === 'https://api.example.org/v1/instagram/images/17900000000000001' && c.m.has(`${O}/img/instagram/17900000000000001`), 'instagram image from ognb, kept 30 days, cached without the query');
  r = await instagramImage(rt(c), `${O}/img/instagram/17900000000000001`, '17900000000000001');
  ok(r.status === 200 && seen.length === 1, 'instagram image from the edge cache');
  reply = () => new Response('<html>', { headers: { 'Content-Type': 'text/html' } });
  ok((await instagramImage(rt(fakeCache()), `${O}/img/instagram/17900000000000002`, '17900000000000002')).status === 502, 'not an image -> 502');
  reply = () => new Response(null, { status: 404 });
  ok((await instagramImage(rt(fakeCache()), `${O}/img/instagram/17900000000000003`, '17900000000000003')).status === 404, 'ognb 404 -> 404');
  reply = () => Response.json({ shortcode: 'AAAAAAAAAAA', media: 'photo', gone: false });
  ok((await instagramPost(rt(fakeCache()), O, 'AAAAAAAAAAA')).shortcode === 'AAAAAAAAAAA' && seen.at(-1) === 'https://api.example.org/v1/instagram/posts/AAAAAAAAAAA', 'instagram post by shortcode');
  reply = () => new Response(null, { status: 404 });
  ok((await instagramPost(rt(fakeCache()), O, 'BBBBBBBBBBB')) === 'missing', 'unknown post -> missing');
}

// 公众号：原文地址换成跳转页的 id
{
  const sn = 'a'.repeat(32);
  ok(wechatToId(`http://mp.weixin.qq.com/s?__biz=MzA5NzM5MTU2MQ==&mid=2247483649&idx=1&sn=${sn}#rd`) === `MzA5NzM5MTU2MQ==~2247483649~1~${sn}`, 'wechat url -> id (biz, mid, idx, sn)');
  ok(wechatToId('https://example.com/s?__biz=x&mid=1&idx=1&sn=' + sn) === null && wechatToId('not a url') === null
     && wechatToId('http://mp.weixin.qq.com/s?__biz=x&mid=1&idx=1') === null && wechatToId(`http://mp.weixin.qq.com/s?__biz=x&mid=a&idx=1&sn=${sn}`) === null
     && wechatToId('http://mp.weixin.qq.com/s/AbCdEf') === null, 'other hosts, missing or bad params, short links -> null');
}

// 缓存新鲜期：后台勾选这类小数据 1 分钟，抽样的大池子 10 分钟
{
  const cache = fakeCache();
  const seen = [];
  globalThis.fetch = async (u) => { seen.push(String(u)); return Response.json({ items: [{ id: 'x', title: 't' }] }); };
  const age = async (minutes) => {
    for (const [k, v] of [...cache.m]) cache.m.set(k, new Response(await v.text(), { headers: { 'x-edge-cache-fetched-at': String(Date.now() - minutes * 60 * 1000) } }));
  };
  await doubanWorks(rt(cache), O);
  await flickrPhotos(rt(cache), O);
  ok(seen.length === 2, 'both fetched once');
  await doubanWorks(rt(cache), O);
  await flickrPhotos(rt(cache), O);
  ok(seen.length === 2, 'both still fresh right away');
  await age(2);
  await doubanWorks(rt(cache), O);
  await flickrPhotos(rt(cache), O);
  ok(seen.length === 3 && seen[2].includes('/v1/douban/works'), 'after 2 minutes only the admin-set data (featured works) is fetched again, the random pool is still fresh');
  await age(11);
  await flickrPhotos(rt(cache), O);
  ok(seen.at(-1).includes('/v1/piwigo/random'), 'the random pool refreshes after 10 minutes');
}

// Piwigo 的照片：各尺寸经 ognb 取对应的一档；srcset 里同一个宽度只列一次
{
  const d = (kind, width) => ({ url: `piwigo:${kind}`, width, height: Math.round((width * 2) / 3) });
  const sizes = { sq: d('square', 150), t: d('thumb', 100), s: d('2small', 240), n: d('xsmall', 320), w: d('small', 400),
    m: d('medium', 500), z: d('large', 640), c: d('xlarge', 800), l: d('xxlarge', 1024), h: d('3xlarge', 1600), k: d('4xlarge', 2048) };
  const big = flickrBigImage('7', sizes);
  ok(big.src === '/image/7' && big.width === 1024 && big.srcset === '/image/7/n 320w, /image/7/w 400w, /image/7/m 500w, /image/7/z 640w, /image/7/c 800w, /image/7/l 1024w',
     'srcset: ' + big.srcset);
  const narrow = flickrBigImage('7', { n: d('xsmall', 320), m: d('medium', 450), l: d('xxlarge', 450) });
  ok(narrow.srcset === '/image/7/n 320w, /image/7/l 450w', 'a small original gives the same width twice -> one srcset entry: ' + narrow.srcset);
  const seen = [];
  let mode = 'ok';
  globalThis.fetch = async (url, opts) => {
    seen.push(url.replace('https://api.example.org', '') + (opts.headers['If-None-Match'] ? ' 带版本' : ''));
    if (mode === 'down') throw new TypeError('fetch failed');
    if (mode === 'gone') return new Response('{}', { status: 404 });
    if (opts.headers['If-None-Match'] === '"v1"') return new Response(null, { status: 304 });
    return new Response('img', { headers: { 'Content-Type': 'image/jpeg', ETag: '"v1"' } });
  };
  const c = fakeCache();
  const get = (size, headers) => flickrPhotoImage(rt(c), new Request(`${O}/image/7`, { headers }), '7', size);
  const age = () => { for (const [k, res] of c.m) { const h = new Headers(res.headers); h.set('X-Fetched-At', '0'); c.m.set(k, new Response(res.clone().body, { headers: h })); } };
  let r = await get('s');
  ok(r.status === 200 && r.headers.get('Content-Type') === 'image/jpeg' && seen.join() === '/v1/piwigo/images/7?size=s', 'one request per image: ' + seen.join());
  r = await get(null);
  ok(seen.at(-1) === '/v1/piwigo/images/7?size=l' && !r.headers.get('Link'), 'default size is l');
  await get('max');
  ok(seen.at(-1) === '/v1/piwigo/images/7?size=k', 'max -> the largest');
  const n = seen.length;
  r = await get('l');
  ok(r.headers.get('Link') === `<${O}/image/7>; rel="canonical"` && seen.length === n, 'explicit default points at the canonical address, cached');
  ok((await get('l', { 'If-None-Match': '"v1"' })).status === 304, 'browser has this version -> 304');
  age();
  r = await get('l');
  ok(r.status === 200 && (await r.text()) === 'img' && seen.at(-1) === '/v1/piwigo/images/7?size=l 带版本', 'after a while ask ognb with the version, unchanged -> keep the copy');
  age();
  mode = 'down';
  ok((await get('l')).status === 200, 'ognb down -> the old copy');
  ok((await get('z')).status === 502, 'ognb down, nothing cached -> 502');
  mode = 'gone';
  ok((await get('l')).status === 404, 'photo taken off the site -> 404');
}

// 精选的配图：只给被某部作品选作配图的图
{
  const W = (id, photo, link) => ({ id, title: 't', showcase: { intro: '', photo: photo ? { id: photo, width: 1619, height: 1080 } : null, link: link ?? '' } });
  const cache = fakeCache();
  const seen = [];
  globalThis.fetch = async (u) => {
    seen.push(String(u));
    if (String(u).endsWith('/v1/douban/works')) return Response.json({ items: [W('1', '2934888760'), W('2', null, 'https://example.com')] });
    return new Response(new Uint8Array([0xff, 0xd8, 1]), { headers: { 'Content-Type': 'image/jpeg' } });
  };
  const photo = (id) => doubanPhoto(rt(cache), `${O}/img/douban-photo/${id}?x=1`, id);
  let r = await photo('2934888760');
  ok(r.status === 200 && r.headers.get('Content-Type') === 'image/jpeg' && seen.some((u) => u.endsWith('/v1/douban/photos/2934888760')) && cache.m.has(`${O}/img/douban-photo/2934888760`),
     'a chosen photo is fetched from ognb and cached without the query');
  const n = seen.length;
  r = await photo('2934888747');
  ok(r.status === 404 && seen.length === n, 'a gallery photo nobody chose -> 404, the photo is never asked for');
  ok((await photo('abc')).status === 404 && (await photo('')).status === 404 && (await photo('1/2')).status === 404, 'bad ids -> 404');
}
process.exit(fails ? 1 : 0);
