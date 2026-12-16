// 界面语言（src/i18n/）：20 种文字表的键、占位符要跟原文一致；选语言的先后次序。不联网。
import { TABLES, resolveLang, translator, dirOf, langSelect } from '../src/i18n/index.ts';
import instance from '../src/lib/instance.ts';

let failed = 0;
const ok = (cond, name, extra = '') => { console.log(`${cond ? 'PASS' : 'FAIL'} ${name}${extra ? `: ${extra}` : ''}`); if (!cond) failed++; };

const base = TABLES['zh-cn'];
const holes = (s) => [...s.matchAll(/\{\w+\}/g)].map((m) => m[0]).sort().join();
ok(Object.keys(TABLES).length === 20, '20 languages');
for (const [lang, table] of Object.entries(TABLES)) {
  const missing = Object.keys(base).filter((k) => !table[k]?.trim());
  const extra = Object.keys(table).filter((k) => !(k in base));
  const bad = Object.keys(base).filter((k) => table[k] && holes(table[k]) !== holes(base[k]));
  ok(!missing.length && !extra.length && !bad.length, `${lang}: keys and placeholders`, [...missing, ...extra, ...bad].slice(0, 5).join(' '));
}
ok(resolveLang('ja', 'fr') === 'ja' && resolveLang(undefined, 'fr-FR,fr;q=0.9') === 'fr', 'cookie wins over Accept-Language');
ok(resolveLang('xx', 'zh-TW') === 'zh-tw' && resolveLang(undefined, 'zh-CN,zh;q=0.9') === 'zh-cn', 'chinese variants');
ok(resolveLang(undefined, null) === 'en' && resolveLang(undefined, 'sw') === 'en', 'nothing reported -> English');
ok(translator('en')('album.photos', { n: 3 }) === 'Photos: 3' && translator('zh-cn')('site.name') === (instance.text['zh-cn']?.['site.name'] ?? instance.site) && translator('de')('site.name') === (instance.text.de?.['site.name'] ?? instance.site), 'placeholders and site name');
ok(dirOf('ar') === 'rtl' && dirOf('he') === 'rtl' && dirOf('zh-cn') === 'ltr', 'direction');
ok((langSelect('ko').match(/<option /g) ?? []).length === 20 && langSelect('ko').includes('value="ko" selected'), 'selector lists all, current selected');
process.exit(failed ? 1 : 0);
