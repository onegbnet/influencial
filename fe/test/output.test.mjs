// 测 src/lib/output.ts：向后端要首页的现场选取（带地区、栏目，不走缓存）、取不到返回 null、按栏目取条目。不联网。
// 用法（在 fe/ 下）：node --experimental-strip-types test/one.test.mjs
import { homeOutputs, sectionItems, sectionOutputs, rawOf, imageOf, pickVariant } from '../src/lib/output.ts';
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };

const out = (key, names) => ({ type: ['OrderedCollection', 'Output'], key, section: { name: key }, view: 'list',
  selection: { template: {}, result: {} }, totalItems: names.length, published: '2026-12-15T00:00:00Z',
  orderedItems: names.map((n) => ({ id: `https://example.org/items/x/${n}`, type: 'Note', platform: 'x', name: n, url: `/to/x/${n}` })) });
let mode = 'ok', urls = [];
globalThis.fetch = async (url, opts) => {
  urls.push(url);
  if (opts.headers.Authorization !== 'Bearer t') throw new Error('bad auth header');
  if (mode === 'down') throw new TypeError('fetch failed');
  if (mode === '503') return new Response('{"error":"site_db_not_configured"}', { status: 503 });
  if (mode === 'junk') return new Response('<html>', { status: 200 });
  return new Response(JSON.stringify({ '@context': [], outputs: [out('interests', ['a', 'b']), out('updates', ['c']), out('interests', ['d'])] }), { status: 200 });
};
const rt = { env: { INFLUENCIAL_API_TOKEN: 't' }, ctx: { waitUntil: (p) => p } };

const got = await homeOutputs(rt, 'CN');
ok(urls.at(-1) === 'https://api.example.org/v1/home?region=CN' && got.length === 3, `asks with region: ${urls.at(-1)}`);
await homeOutputs(rt, undefined, 'interests');
ok(urls.at(-1) === 'https://api.example.org/v1/home?section=interests', `section only: ${urls.at(-1)}`);
await homeOutputs(rt, undefined);
ok(urls.at(-1) === 'https://api.example.org/v1/home', `no query when nothing to say: ${urls.at(-1)}`);
ok(sectionItems(got, 'interests').map((i) => i.name).join() === 'a,b,d', 'section items join the cells in order');
ok(sectionItems(got, 'works').length === 0, 'missing section -> empty');
for (const m of ['down', '503', 'junk']) {
  mode = m;
  ok(await homeOutputs(rt, 'US') === null, `${m} -> null (error page)`);
}
mode = 'ok';
ok(await homeOutputs({ env: {} }, 'US') === null, 'no token -> null');

ok(sectionOutputs(got, 'interests').length === 2 && sectionOutputs(got, 'works').length === 0, 'section outputs: one per cell');

// 原始号、图、地理位置中立的那一份
ok(rawOf('https://example.org/items/wordpress.post/diary%2F12') === 'diary/12' && rawOf('https://example.org/items/x/7') === '7', 'raw id');
ok(JSON.stringify(imageOf({ type: 'Image', url: '/img/a', width: 3, height: 2 })) === '{"src":"/img/a","width":3,"height":2}', 'plain image');
const bili = imageOf({ type: 'Image', width: 640, height: 400, url: [320, 640, 960].map((w) => ({ type: 'Link', href: `/img/bilibili/${w}/f.jpg`, width: w })) });
ok(bili.src === '/img/bilibili/640/f.jpg' && bili.srcset === '/img/bilibili/320/f.jpg 320w, /img/bilibili/640/f.jpg 640w, /img/bilibili/960/f.jpg 960w',
   'image with sizes: src is the card size, srcset lists all');
ok(imageOf(null) === null && imageOf(undefined) === null, 'no image');
const b = { platform: 'bilibili', preferRegion: ['CN'] }, y = { platform: 'youtube', preferRegion: ['*'] };
ok(pickVariant([b, y], 'CN') === b && pickVariant([b, y], 'US') === y && pickVariant([b, y], undefined) === y, 'mainland gets bilibili, elsewhere youtube');
ok(pickVariant([b], 'US') === b && pickVariant([], 'CN') === null, 'only one copy: everyone gets it');

if (fails) process.exit(1);
