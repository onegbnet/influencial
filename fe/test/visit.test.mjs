// 测 src/lib/visit.ts：哪些请求记访问、爬虫过滤、交给 ognb 的内容、页面脚本回报的过滤。不联网。
// 用法（在 fe/ 下）：node --experimental-strip-types test/visit.test.mjs
import { isBotUA, shouldRecord, visitPayload, enrichBody, SKIP_COOKIE, REFRESH_HEADER, impressionVisit, impressionPayload } from '../src/lib/visit.ts';
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };

const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1';
const req = (path, headers = {}, method = 'GET') => {
  const url = new URL('https://example.org' + path);
  return [new Request(url, { method, headers: { 'User-Agent': IPHONE, ...headers } }), url];
};

ok(!isBotUA(IPHONE), 'a phone browser is not a bot');
for (const ua of ['Googlebot/2.1', 'Mozilla/5.0 (compatible; bingbot/2.0)', 'curl/8.5.0', 'python-requests/2.31', 'Mozilla/5.0 HeadlessChrome/129', 'facebookexternalhit/1.1', ''])
  ok(isBotUA(ua), `bot ua: ${JSON.stringify(ua)}`);

ok(shouldRecord(...req('/')), 'home page recorded');
ok(shouldRecord(...req('/books')), 'other pages recorded');
ok(shouldRecord(...req('/to/zhihu/answer/123')), 'jump pages recorded');
ok(['/to/map/point/31.236577%2C121.469607', '/to/cc/license/by-sa-4.0', '/to/github/repo/a.js', '/wiki/1.1'].every((p) => shouldRecord(...req(p))), 'dotted page paths recorded');
ok(shouldRecord(...req('/photo/28555425677')) && shouldRecord(...req('/album/72157718651503906')), 'photo and album pages recorded');
for (const p of ['/admin', '/admin/stats', '/api/visit', '/img/douban/1/s1.jpg', '/img/flickr/65535/1_ab_k.jpg', '/img/28555425677', '/img/k/28555425677', '/_astro/x.js', '/visit.js', '/favicon.png'])
  ok(!shouldRecord(...req(p)), `not recorded: ${p}`);
ok(!shouldRecord(...req('/', {}, 'POST')), 'POST not recorded');
ok(!shouldRecord(...req('/', { 'User-Agent': 'Googlebot/2.1' })), 'crawler not recorded');
ok(!shouldRecord(...req('/', { 'Sec-Purpose': 'prefetch' })), 'prefetch not recorded');
ok(!shouldRecord(...req('/', { Cookie: `theme=dark; ${SKIP_COOKIE}=1` })), 'device opted out not recorded');
ok(shouldRecord(...req('/', { Cookie: `${SKIP_COOKIE}=` })), 'cleared opt-out cookie -> recorded');
ok(!shouldRecord(...req('/', { [REFRESH_HEADER]: '5f0c6a47-6a0b-4c55-9d2e-8f1d2b3c4d5e' })), 'home refresh (logo click, swapped in place) is not a new visit');

const [r, u] = req('/?utm_source=wechat', { Referer: 'https://weibo.com/u/1', 'CF-Connecting-IP': '1.2.3.4', 'Accept-Language': 'zh-CN,zh;q=0.9' });
const p = visitPayload('5f0c6a47-6a0b-4c55-9d2e-8f1d2b3c4d5e', r, u, { country: 'CN', city: 'Shanghai', asn: 4134, asOrganization: 'China Telecom', latitude: '31.2', botManagement: { score: 1 } });
ok(p.host === 'example.org' && p.path === '/' && p.query === '?utm_source=wechat' && p.referrer === 'https://weibo.com/u/1' && p.ip === '1.2.3.4' && p.ua === IPHONE
   && p.language.startsWith('zh-CN') && p.cf.city === 'Shanghai' && p.cf.asn === 4134 && !('botManagement' in p.cf), 'payload carries request + geo, only known geo fields');
ok(JSON.stringify(visitPayload('x', r, u, undefined).cf) === '{}', 'no geo -> empty cf');

const ID = '5F0C6A47-6A0B-4C55-9D2E-8F1D2B3C4D5E';
const e = enrichBody({ id: ID, s: 390.4, tp: 5, b: 0, t: 'x'.repeat(400), junk: 1, d: 'nope' });
ok(e && e.id === ID.toLowerCase() && e.body.s === 390 && e.body.tp === 5 && e.body.b === 0 && e.body.t.length === 300
   && !('junk' in e.body) && !('d' in e.body), `enrich body filtered: ${JSON.stringify(e && e.body).slice(0, 80)}`);
ok(enrichBody({ id: ID, d: 42 }).body.d === 42, 'duration only');
ok(enrichBody({ id: 'not-a-uuid', s: 1 }) === null && enrichBody({ id: ID }) === null && enrichBody(null) === null && enrichBody('x') === null,
   'bad id / nothing to report -> null');

// 展示统计：记在哪次访问名下
const VID = '5f0c6a47-6a0b-4c55-9d2e-8f1d2b3c4d5e';
ok(JSON.stringify(impressionVisit(...req('/'), VID)) === JSON.stringify({ visit: VID, via: 'load' }), 'normal page load: recorded under this visit');
ok(JSON.stringify(impressionVisit(...req('/', { [REFRESH_HEADER]: VID.toUpperCase() }), undefined)) === JSON.stringify({ visit: VID, via: 'refresh' }),
   'home refresh: recorded under the page\'s own visit (id lower-cased)');
ok(impressionVisit(...req('/', { [REFRESH_HEADER]: 'not-a-uuid' }), undefined) === null && impressionVisit(...req('/', { [REFRESH_HEADER]: '1' }), undefined) === null, 'refresh with a bad visit id -> not recorded');
ok(impressionVisit(...req('/', { [REFRESH_HEADER]: VID, 'User-Agent': 'Googlebot/2.1' }), undefined) === null
   && impressionVisit(...req('/', { [REFRESH_HEADER]: VID, Cookie: `${SKIP_COOKIE}=1` }), undefined) === null
   && impressionVisit(...req('/', { [REFRESH_HEADER]: VID }, 'POST'), undefined) === null, 'refresh from a crawler / opted-out device / non-GET -> not recorded');
ok(impressionVisit(...req('/'), undefined) === null, 'no visit id and no refresh header (prefetch, crawler, opted-out) -> not recorded');
const pay = impressionPayload(VID, 'load', 'example.org', [{ kind: 'wechat', id: 12, label: '  长\n标题  ' + 'x'.repeat(300), href: '/to/x' }, ...Array.from({ length: 150 }, (_, i) => ({ kind: 'flickr', id: String(i), label: 'l', href: '/photo/' + i }))]);
ok(pay.items.length === 100 && pay.items[0].id === '12' && pay.items[0].label.startsWith('长 标题 x') && pay.items[0].label.length === 120 && pay.visit_id === VID && pay.via === 'load' && pay.host === 'example.org',
   'payload: at most 100 items, ids as strings, labels single-line and cut to 120');

process.exit(fails ? 1 : 0);
