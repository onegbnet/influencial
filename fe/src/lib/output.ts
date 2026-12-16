// influencial 联邦格式（仓库的 spec/README.md）在前端这一侧：后端的 /v1/home 每次请求现场选取首页各栏，给出「输出」；页面照输出渲染。
// 选取不在这里做（所有者 2026-12-15 定的：选取在后端，每次请求现场选，不预取），所以这份结果也不放边缘缓存。
// 取不到就是取不到：首页显示出错页（所有者定的），不拿旧结果顶替。

import { backendFetch } from './backend.ts';

type Runtime = App.Locals['runtime'] | undefined;

// 平台上的用户：条目的作者。
export interface OneActor {
  type: string;
  name: string;
  url?: string;
  platform?: string;
}

// GitHub 仓库最新的几笔提交（ForgeFed 的 Commit）。
export interface OneCommit {
  type: 'Commit';
  hash: string;
  // 提交说明的第一行。
  summary: string;
  committed: string | null;
  branch: string;
}

// 链接（AS2 的 Link）：图的各档尺寸、作品专站这类附带的链接。
export interface OneLink {
  type: 'Link';
  href: string;
  width?: number;
  height?: number;
  rel?: string[];
  name?: string;
}

// 图（AS2 的 Image）：url 是一个地址，或几档尺寸的 Link（B站封面那样），width、height 是卡片上用的那一档。
export interface OneImage {
  type: 'Image';
  url: string | OneLink[];
  width: number;
  height: number;
  // 题注（豆瓣图库里给这张图填的标题）。
  name?: string;
}

// 同一个作品在另一个平台上的那一份（地理位置中立的视频：B站一份、YouTube 一份），渲染时按访客在哪挑。
export interface OneVariant {
  platform: string;
  id: string;
  url: string;
  name: string;
  published: string | null;
  image: OneImage | null;
  // 偏向哪些地区（ISO 3166 代码，* 是别处）。
  preferRegion: string[];
}

// 一条条目（spec 第 4 节）。字段随类型不同，这里列出渲染器用得到的。文字照平台给的原样（微博是 HTML，摘要里有 [图片] 占位词），显示前由页面洗。
export interface OneItem {
  id: string;
  type: string | string[];
  platform: string;
  name?: string;
  summary?: string;
  content?: string;
  mediaType?: string;
  // 站内地址：本站页面或跳转页 /to/…
  url: string;
  published?: string | null;
  updated?: string | null;
  // 只有日期（出版年份）的，不是时刻。
  datePublished?: string;
  alternativeHeadline?: string;
  attributedTo?: OneActor;
  heat?: number;
  // 分类：豆瓣评论是 book / movie / music，Instagram 是 single / carousel / video，照片是 photo / video，WordPress 文章、维基条目是分类名的列表。
  category?: string | string[];
  // WordPress 文章所在的站点。
  context?: { type: string; id: string; name: string };
  itemReviewed?: { name: string; category: string };
  isPartOf?: string;
  image?: OneImage;
  attachment?: (OneImage | OneLink)[];
  variant?: OneVariant[];
  featured?: boolean;
  recent?: OneCommit[];
}

// 一次选取的结果（spec 第 5 节）。key 是栏目在站上的号；selection.result 里 pool 是挑中的池子（知乎的 latest / hot / random、豆瓣评论的 book……），
// mode 是作品栏挑中的模式（list / featured）。
export interface OneOutput {
  type: string[];
  key: string;
  section: { name: string };
  view: 'region' | 'card' | 'feature' | 'list';
  selection: { template: unknown; result: { pool?: string; mode?: string; pick?: string; coin?: string } };
  totalItems: number;
  orderedItems: OneItem[];
  published: string;
}

// 首页等后端选取最多等多久：平时一两百毫秒，后端刚重启、条目还没进缓存时要一两秒；等不到就是出错页，所以比别的请求宽一些。
const HOME_TIMEOUT_MS = 6000;

// 现场选取首页各栏。country 是 Cloudflare 给的访客国家代码；section 给了就只选那一栏。取不到返回 null。
export async function homeOutputs(runtime: Runtime, country: string | undefined, section?: string | null): Promise<OneOutput[] | null> {
  const q = new URLSearchParams();
  if (country) q.set('region', country);
  if (section) q.set('section', section);
  const res = await backendFetch(runtime, `/v1/home${q.size ? `?${q}` : ''}`, undefined, HOME_TIMEOUT_MS);
  if (!res?.ok) return null;
  try {
    const body = (await res.json()) as { outputs?: OneOutput[] };
    return Array.isArray(body.outputs) ? body.outputs : null;
  } catch {
    return null;
  }
}

// 某一栏的条目（一栏可以有几格，按格的先后接起来）；这一栏不在输出里是空数组。
export function sectionItems(outputs: OneOutput[], key: string): OneItem[] {
  return outputs.filter((o) => o.key === key).flatMap((o) => o.orderedItems);
}

// 某一栏的各格（一格一份输出），按先后排。
export function sectionOutputs(outputs: OneOutput[], key: string): OneOutput[] {
  return outputs.filter((o) => o.key === key);
}

// 条目在平台上的原始号：标识的最后一段（展示统计记的号用它）。
export function rawOf(id: string): string {
  return decodeURIComponent(id.slice(id.lastIndexOf('/') + 1));
}

// 卡片上的一张图：src、宽高，几档尺寸的另给 srcset。
export function imageOf(img: OneImage | null | undefined): { src: string; srcset?: string; width: number; height: number } | null {
  if (!img) return null;
  if (typeof img.url === 'string') return { src: img.url, width: img.width, height: img.height };
  const links = img.url.filter((l) => l.href);
  if (links.length === 0) return null;
  const main = links.find((l) => l.width === img.width) ?? links[links.length - 1];
  return { src: main.href, srcset: links.map((l) => `${l.href} ${l.width}w`).join(', '), width: img.width, height: img.height };
}

// 地理位置中立：这位访客看哪一份——偏向他所在地区的那份，没有就看偏向「别处」（*）的，再没有就第一份。
export function pickVariant(variants: OneVariant[], country: string | undefined): OneVariant | null {
  return variants.find((v) => !!country && v.preferRegion.includes(country))
    ?? variants.find((v) => v.preferRegion.includes('*'))
    ?? variants[0] ?? null;
}
