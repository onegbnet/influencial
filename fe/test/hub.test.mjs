// 测 src/lib/hub.ts：哪些主机名是中枢、旧 NeoDB 地址跳去 social.example.org、中枢上有哪些地址。不联网。
// 用法（在 fe/ 下）：node --experimental-strip-types test/hub.test.mjs
import { HUB_PATHS, HUB_SITES, isHubHost, movedRedirect } from '../src/lib/hub.ts';
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };

ok(isHubHost('example.org') && isHubHost('hub.example.pages.dev'), 'hub hosts');
ok(!isHubHost('site.example') && !isHubHost('dev.example.pages.dev') && !isHubHost('social.example.org') && !isHubHost('x.example.org'), 'site hosts are not the hub');

const r = (p) => movedRedirect(new URL(p, 'https://example.org'));
ok(r('/book/3fG8kq') === 'https://social.example.org/book/3fG8kq', 'item page');
ok(r('/movie/abc/?x=1') === 'https://social.example.org/movie/abc/?x=1', 'query kept');
ok(r('/@owner/posts/123/') === 'https://social.example.org/@owner/posts/123/', 'post page');
ok(r('/~neodb~/book/x') !== null && r('/m/item/a.jpg') !== null && r('/collection/x') !== null && r('/album/x') !== null, 'other NeoDB paths');
ok(r('/') === null && r('/ns') === null && r('/@owner') === null && r('/users/owner') === null && r('/books') === null && r('/bookx/1') === null, 'not NeoDB-only paths');

ok(HUB_PATHS.includes('/') && HUB_PATHS.includes('/ns') && !HUB_PATHS.includes('/admin') && !HUB_PATHS.includes('/hub'), 'hub paths');
ok(HUB_SITES.some((s) => s.host === 'site.example'), 'site.example listed');

if (fails) { console.log(`${fails} failed`); process.exit(1); }
