// 测 src/lib/to.ts：首页拼出的 /to/… 链接都能查到对的去处和栏目，对不上的路径一律查不到。不联网。
// 用法（在 fe/ 下）：node --experimental-strip-types test/to.test.mjs
import { toLink, resolveTo, zhihuAnswerOf, workSiteId } from '../src/lib/to.ts';
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };
const via = (link) => resolveTo(new URL(link, 'https://example.org').pathname);
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

ok(toLink('zhihu', 'answer', '2094908918275249748') === '/to/zhihu/answer/2094908918275249748', 'zhihu link');
ok(toLink('weibo', 'AAircjPbk') === '/to/weibo/AAircjPbk', 'weibo link has no type segment');
ok(same(via(toLink('flickr', 'photo', '50000')), { target: 'https://www.flickr.com/photo.gne?id=50000', section: '影像' }) && via('/to/flickr/photo/x') === null, 'flickr photo link');
ok(same(via(toLink('flickr', 'album', '72157718651503906')), { target: 'https://flic.kr/s/aHsmUQJAfw', section: '影像' }), 'flickr album short link (17-digit id, base58 via BigInt)');

const WX_SN = 'b'.repeat(32);
const cases = [
  [['zhihu', 'answer', '2094908918275249748'], 'https://www.zhihu.com/answer/2094908918275249748', '动态'],
  [['zhihu', 'article', '123'], 'https://zhuanlan.zhihu.com/p/123', '动态'],
  [['zhihu', 'pin', '123'], 'https://www.zhihu.com/pin/123', '动态'],
  [['zhihu', 'zvideo', '123'], 'https://www.zhihu.com/zvideo/123', '影像'],
  [['zhihu', 'question', '123'], 'https://www.zhihu.com/question/123', '动态'],
  [['weibo', 'AAircjPbk'], 'https://m.weibo.cn/status/AAircjPbk', '思想'],
  [['weibo', 'iqAsya'], 'https://m.weibo.cn/status/iqAsya', '思想'],
  [['douban', 'book', '37301758'], 'https://book.douban.com/subject/37301758/', '作品'],
  [['douban', 'review', '1137026'], 'https://www.douban.com/review/1137026/', '动态'],
  [['bilibili', 'video', 'BV1Dj421o7UM'], 'https://www.bilibili.com/video/BV1Dj421o7UM', '影像'],
  [['bilibili', 'list', 'ss2293257'], 'https://space.bilibili.com/200000002/lists/2293257?type=season', '影像'],
  [['bilibili', 'list', 'sr789410'], 'https://space.bilibili.com/200000002/lists/789410?type=series', '影像'],
  [['youtube', 'video', 'dQw4w9WgXcQ'], 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', '影像'],
  [['github', 'repo', 'myproject'], 'https://github.com/exampleorg/myproject', '兴趣'],
  [['github', 'repo', 'my.repo_name-2'], 'https://github.com/exampleorg/my.repo_name-2', '兴趣'],
  [['github', 'org', 'exampleorg'], 'https://github.com/exampleorg', '兴趣'],
  [['douban', 'personage', '10000001'], 'https://www.douban.com/personage/10000001/', '作品'],
  [['wechat', 'article', `MzA5NzM5MTU2MQ==~2247483649~1~${WX_SN}`], `https://mp.weixin.qq.com/s?__biz=MzA5NzM5MTU2MQ==&mid=2247483649&idx=1&sn=${WX_SN}#wechat_redirect`, '动态'],
  [['instagram', 'post', 'DCabc_123-x'], 'https://www.instagram.com/p/DCabc_123-x/', '影像'],
  [['wikipedia', 'en', 'Banteay Kdei'], 'https://en.wikipedia.org/wiki/Banteay_Kdei', '影像'],
  [['wikipedia', 'zh', '斑黛喀蒂寺'], 'https://zh.wikipedia.org/wiki/%E6%96%91%E9%BB%9B%E5%96%80%E8%92%82%E5%AF%BA', '影像'],
  [['wikipedia', 'zh-classical', '柏立基'], 'https://zh-classical.wikipedia.org/wiki/%E6%9F%8F%E7%AB%8B%E5%9F%BA', '影像'],
  [['wikipedia', 'en', 'AC/DC'], 'https://en.wikipedia.org/wiki/AC/DC', '影像'],
  [['wikipedia', 'en', 'Category:Foo (bar)?x=1&y=2#z'], 'https://en.wikipedia.org/wiki/Category:Foo_(bar)%3Fx%3D1%26y%3D2%23z', '影像'],
];
for (const [parts, target, section] of cases) {
  ok(same(via(toLink(...parts)), { target, section }), `${parts.join('/')} -> ${section} ${target}`);
}

ok(same(resolveTo('/to/zhihu/answer/123/'), { target: 'https://www.zhihu.com/answer/123', section: '动态' }), 'trailing slash ok');
for (const p of [
  '/', '', '/to', '/to/',
  '/zhihu/answer/123', '/weibo/AAircjPbk', '/x/zhihu/answer/123', '/TO/zhihu/answer/123',
  '/to/zhihu/answer/12a', '/to/zhihu/answer', '/to/zhihu/123', '/to/zhihu/post/123', '/to/zhihu/answer/123/x',
  '/to/weibo/status/AAircjPbk', '/to/weibo/AA%2Fx', '/to/weibo/..', '/to/twitter/123', '/to/ZHIHU/answer/123',
  '/to/douban/37301758', '/to/douban/movie/37301758', '/to/douban/book/s123', '/to/douban/review/x1',
  '/to/bilibili/video/BV123', '/to/bilibili/video/av170001', '/to/bilibili/list/2293257', '/to/bilibili/list/sx1',
  '/to/youtube/video/short', '/to/youtube/video/dQw4w9WgXcQx',
  '/to/github/repo/..', '/to/github/repo/.', '/to/github/myproject', '/to/github/repo/a%2Fb', '/to/github/repo/a%20b',
  '/to/github/org/-x', '/to/github/org/a--b', '/to/github/org/a.b', '/to/douban/personage/x1',
  '/to/wikipedia/en', '/to/wikipedia/EN/x', '/to/wikipedia/e/x', '/to/wikipedia/evil.com/x', '/to/wikipedia/en.evil/x', '/to/wikipedia/en/x/y',
  '/to/wikipedia/en/a%0Ab', '/to/map/point/91,0', '/to/map/point/0,181', '/to/map/point/31.2', '/to/map/point/31.2,evil.com', '/to/cc/license/by-4.0', '/to/wikipedia/-en/x', '/to/wikipedia/1en/x',
]) ok(resolveTo(p) === null, `no redirect: ${p}`);
const place = resolveTo(toLink('map', 'point', '47.609204,-122.340810'));
ok(place?.direct && place.target.startsWith('https://cn.bing.com/maps?cp=47.609204~-122.34081&'), 'map point redirects straight to Bing');
const license = resolveTo(toLink('cc', 'license', 'by-sa-4.0'));
ok(license?.direct && license.target === 'https://creativecommons.org/licenses/by-sa/4.0/', 'license redirects straight to CC');
ok(!resolveTo('/to/weibo/AAircjPbk')?.direct, 'other links keep the jump page');
ok(via(toLink('weibo', 'a/b')) === null, 'toLink escapes slashes, bad id does not resolve');
ok(zhihuAnswerOf('/to/zhihu/answer/2094908918275249748') === '2094908918275249748' && zhihuAnswerOf('/to/zhihu/answer/123/') === '123',
   'zhihu answer path gives the answer id');
ok([toLink('zhihu', 'article', '123'), toLink('zhihu', 'zvideo', '123'), toLink('weibo', 'AAircjPbk'), '/to/zhihu/answer/12a', '/to/zhihu/excerpt/123']
  .every((p) => zhihuAnswerOf(p) === null), 'only zhihu answers have an answer id');
ok(resolveTo('/to/zhihu/excerpt/123') === null, 'no separate excerpt route');

// 作品专站：/to/work/{条目号}，地址在 ognb 里，跳转页自己去问；这里只认路径
ok(workSiteId('/to/work/10000002') === '10000002' && workSiteId('/to/work/10000002/') === '10000002', 'work site path -> subject id');
ok(workSiteId('/to/work/abc') === null && workSiteId('/to/work/') === null && workSiteId('/to/work/1/2') === null && workSiteId('/to/zhihu/answer/1') === null, 'other paths -> null');
ok(resolveTo('/to/work/10000002') === null, 'the static table never resolves it (no open redirect): the page asks ognb');
process.exit(fails ? 1 : 0);
