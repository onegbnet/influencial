// 首页的五个栏目各自的栏目页（都还是占位页）。现在没有地方链过去：首页每栏标题右边是就地换一栏的「更多」，内页顶上的栏目名见下面 SECTION_LINK。
import type { Section } from './to';

// 栏目在代码里用中文名当标识，显示出来的名字按界面语言取（i18n/）。
export const SECTION_KEY: Record<Section, string> = {
  思想: 'section.thoughts',
  动态: 'section.updates',
  影像: 'section.media',
  作品: 'section.works',
  兴趣: 'section.interests',
};

export const SECTION_HREF: Record<Section, string> = {
  思想: '/quotes',
  动态: '/blog',
  影像: '/media',
  作品: '/books',
  兴趣: '/projects',
};

// 内页顶上那块（layouts/Base.astro 的 section）的栏目名链到哪。动态、影像、作品、兴趣的栏目名不放链接（所有者 2026-11-26 定的：
// 还没有合理的目标页，至少暂时如此）；要放回来就照上面 SECTION_HREF 填回去。
export const SECTION_LINK: Partial<Record<Section, string>> = {
  思想: SECTION_HREF.思想,
};
