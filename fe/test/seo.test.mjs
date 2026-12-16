// 测 src/lib/seo.ts：预览站不给收录。用法（在 fe/ 下）：node --experimental-strip-types test/seo.test.mjs
import { isPreviewHost, robotsTxt } from '../src/lib/seo.ts';
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };

ok(isPreviewHost('dev.example.pages.dev') && isPreviewHost('4ab12423.example.pages.dev') && isPreviewHost('example.pages.dev'), 'pages.dev hosts are previews');
ok(!isPreviewHost('example.org') && !isPreviewHost('www.example.org') && !isPreviewHost('evilpages.dev.example.com'), 'production is not');
ok(robotsTxt('dev.example.pages.dev') === 'User-agent: *\nDisallow: /\n', 'preview: disallow everything');
ok(robotsTxt('example.org').includes('Disallow: /admin') && !robotsTxt('example.org').includes('Disallow: /\n') && !robotsTxt('example.org').includes('/img'),
   'production: only admin and api blocked, /img open');
process.exit(fails ? 1 : 0);
