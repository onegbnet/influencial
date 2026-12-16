// 界面语言（所有者 2026-12-07 要的）：只翻界面文字，内容（语录、文章、照片标题……）保持原文。
// 支持 ccs 的那 20 种；访客在右侧菜单里选过的记在 lang cookie（经 /api/prefs，ccs 的 prefs.mjs），没选过看浏览器的
// Accept-Language，浏览器没报就用英文。页面在服务端按语言渲染，切换后整页刷新。
// 文字表在 lang/，zh-cn 是原文；缺的键退到英文。新加界面文字先加进 zh-cn 和 en，再补其余各种。
import instance from '../lib/instance.ts';
import { detectLangFromAcceptLanguage, isRTL, renderLangSelect, SUPPORTED_LANGS_DEFAULT } from '../../../../ccs/mjs/runtime/i18n-engine.mjs';
import ar from './lang/ar.mjs';
import da from './lang/da.mjs';
import de from './lang/de.mjs';
import en from './lang/en.mjs';
import eo from './lang/eo.mjs';
import es from './lang/es.mjs';
import fr from './lang/fr.mjs';
import he from './lang/he.mjs';
import it from './lang/it.mjs';
import ja from './lang/ja.mjs';
import ko from './lang/ko.mjs';
import ms from './lang/ms.mjs';
import my from './lang/my.mjs';
import nl from './lang/nl.mjs';
import ta from './lang/ta.mjs';
import th from './lang/th.mjs';
import uk from './lang/uk.mjs';
import vi from './lang/vi.mjs';
import zhCn from './lang/zh-cn.mjs';
import zhTw from './lang/zh-tw.mjs';

export const TABLES: Record<string, Record<string, string>> = {
  en, eo, fr, de, es, it, nl, da, 'zh-cn': zhCn, 'zh-tw': zhTw, ja, ko, ms, vi, th, ta, my, uk, he, ar,
};

// 语言列表里每种语言用自己的名字写（跟 ccs 的 i18n-engine/view.html 一致）。
const NAMES: Record<string, string> = {
  en: 'English', eo: 'Esperanto', fr: 'Français', de: 'Deutsch', es: 'Español', it: 'Italiano', nl: 'Nederlands', da: 'Dansk',
  'zh-cn': '简体中文', 'zh-tw': '繁體中文', ja: '日本語', ko: '한국어', ms: 'Bahasa Melayu', vi: 'Tiếng Việt', th: 'ไทย',
  ta: 'தமிழ்', my: 'မြန်မာ', uk: 'Українська', he: 'עברית', ar: 'العربية',
};

export type Translate = (key: string, vars?: Record<string, string | number>) => string;

export function resolveLang(cookie: string | undefined, acceptLanguage: string | null): string {
  return cookie && SUPPORTED_LANGS_DEFAULT.includes(cookie) ? cookie : detectLangFromAcceptLanguage(acceptLanguage ?? '');
}

export function translator(lang: string): Translate {
  const table = TABLES[lang] ?? TABLES.en;
  // 实例配置里写了这种语言的这一句就用它的；{site}、{person} 是实例的站名和站长。
  const own: Record<string, string> = (instance.text as Record<string, Record<string, string>>)[lang] ?? {};
  return (key, vars) => {
    const s = own[key] ?? table[key] ?? TABLES.en[key] ?? key;
    const all: Record<string, string | number> = { site: instance.site, person: instance.person, ...vars };
    return s.replace(/\{(\w+)\}/g, (m, k) => (k in all ? String(all[k]) : m));
  };
}

export const dirOf = (lang: string): 'rtl' | 'ltr' => (isRTL(lang) ? 'rtl' : 'ltr');
export const isChinese = (lang: string) => lang.startsWith('zh');
export const langSelect = (lang: string) => renderLangSelect({ official: SUPPORTED_LANGS_DEFAULT, currentLang: lang, displayNames: NAMES });
