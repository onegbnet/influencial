// 构建前生成后台锁页（npm 的 prebuild / predev 钩子跑它）：用 ccs 的 lock 模块拼好整页 HTML，
// 写进 src/generated/lock-page.json，Worker 里的 lib/admin.ts 再交给 ccs 的 makeLockModule。
// 拼装器要读 ccs 工作树里的模板（node:fs），进不了 Worker，所以放在构建这一步；锁页的脚本从 jsDelivr
// 按 ccs-pin.json 锁定的版本加载，跟首页的 ccs 模块同一版。
//
// 风格跟首页、后台统一（所有者要的）：本站的配色变量（styles/tokens.css）和锁页的几处形状（styles/lock.css）
// 经 themeCss 交给 ccs，图标、标签页图标换成本站的（ccs 资产包里的站点标识）；深浅色由 lib/admin.ts 按 cookie 每次请求填进 <html>。
//
// 锁页里有一小段内联脚本（window.LOCK_CONFIG=…），本站 CSP 不开 'unsafe-inline'，
// 所以同时算出它的 sha256，middleware.ts 只给锁页的响应在 script-src 里放行这一段。
import { createHash } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { assembleLockPage } from '../../../ccs/mjs/build/lock.mjs';
import instance from '../instance/instance.mjs';
import { assetUrl } from '../src/lib/brand-url.mjs';

const FE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const pin = JSON.parse(await fs.readFile(path.join(FE, 'ccs-pin.json'), 'utf8')).ccs;
const themeCss = (await Promise.all(['tokens.css', 'lock.css'].map((f) => fs.readFile(path.join(FE, 'src/styles', f), 'utf8')))).join('\n');

const html = await assembleLockPage({
  appName: `${instance.adminName} · 后台`,
  unlockPath: '/admin/unlock',
  ccsLockUrl: `gh/onegbnet/ccs@${pin}/lock`,
  themeStyle: 'minimal',
  themeCss,
  // {{CDN_HOST}} 由 renderLockPage 按访客在哪填。
  logoSrc: assetUrl(instance.brand.logo, '{{CDN_HOST}}'),
  faviconHref: assetUrl(instance.brand.favicon, '{{CDN_HOST}}'),
  lang: 'zh-CN',
});

const inline = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
if (inline.length !== 1) throw new Error(`锁页里应该正好一段内联脚本，实际 ${inline.length} 段`);
const scriptHash = `'sha256-${createHash('sha256').update(inline[0]).digest('base64')}'`;

await fs.mkdir(path.join(FE, 'src/generated'), { recursive: true });
await fs.writeFile(path.join(FE, 'src/generated/lock-page.json'), JSON.stringify({ html, scriptHash }) + '\n');
console.log(`lock-page: ${html.length} 字节，内联脚本 ${scriptHash}`);
