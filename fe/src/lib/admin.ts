// 后台（/admin）的门锁和取数。
//
// 门锁是 ccs 的 lock 模块：没有账号，只有一个口令，放在 Pages 的 secret LOCK 里
// 。口令对了就发一个 HttpOnly、SameSite=Strict 的 cookie，值是口令加前缀的 sha256，
// 改口令就等于把所有人踢出去。openWhenUnset: false——没配 LOCK 时一律锁着，不会因为漏配就谁都能进。
// 锁页 HTML 在构建时由 scripts/lock-page.mjs 拼好（拼装器要读 ccs 工作树，进不了 Worker）。
//
// 后台的数据都找后端要，不经边缘缓存（要看的就是现在的样子）；改设置走后端的写接口（INFLUENCIAL_ADMIN_TOKEN）。

import instance from './instance.ts';
import { makeLockModule } from '../../../../ccs/mjs/runtime/lock.mjs';
import { jsdelivrHost } from './cdn';
import lockPage from '../generated/lock-page.json';
import { backendFetch, type BiliVideo, type DoubanWork, type GithubRepo, type YtVideo, type ZhihuItem } from './backend';

type Runtime = App.Locals['runtime'] | undefined;

export const ADMIN_UNLOCK = '/admin/unlock';
export const ADMIN_COOKIE = 'influencial_admin';
// 锁页那段内联脚本的 CSP 哈希，middleware.ts 只给锁页的响应放行它。
export const LOCK_SCRIPT_HASH: string = lockPage.scriptHash;

export const adminLock = makeLockModule({
  cookieName: ADMIN_COOKIE,
  hashPrefix: 'influencial-admin:',
  unlockPath: ADMIN_UNLOCK,
  appName: `${instance.adminName} · 后台`,
  lockPageHtml: lockPage.html,
  openWhenUnset: false,
  // https 才带 Secure：线上（Pages）都是 https，照样带；本地 http 调试时浏览器才收得下这个 cookie。
  cookieSecure: 'auto',
});

// 锁页：明暗跟首页认同一个 theme cookie（ccs theme 模块写的），经 ccs 的 htmlAttrs 填成 <html data-theme>。
export function renderLock(request: Request, cf: { country?: unknown } | undefined): Response {
  const theme = /(?:^|;\s*)theme=(dark|light)(?:;|$)/.exec(request.headers.get('Cookie') ?? '')?.[1];
  return adminLock.renderLockPage(jsdelivrHost(cf), { htmlAttrs: theme ? ` data-theme="${theme}"` : '' });
}

// 后台的写请求（表单提交、解锁）只收本站页面发来的：cookie 已经是 SameSite=Strict，这里再看一眼 Origin。
export function sameOrigin(request: Request, origin: string): boolean {
  return request.headers.get('Origin') === origin;
}

export interface JobStatus {
  state: string;
  message: string;
  at: number;
  last_ok?: number;
}

export interface OgnbStatus {
  zhihu: { total: number; with_body: number; gone: number; last_full_list_at: string | null };
  weibo: { total: number; quotes: number };
  douban: { works: number; covers: number };
  douban_reviews: { total: number; with_content: number };
  flickr: { photos: number; videos: number; albums: number; collections: number };
  bilibili?: { videos: number; collections: number };
  youtube?: { videos: number };
  // shown：这个站点勾选了几篇（只有勾选的在网站上显示）。
  wordpress?: { posts: number; pages: number; sites: number; shown?: number };
  wechat?: { articles: number; shown: number };
  // GitHub：组织的公开仓库，shown 是这个站点勾选了、首页「兴趣」栏列的。
  github?: { repos: number; shown: number };
  // Wikimedia Commons：账号上传的文件，used 是现在还有 Wikipedia 页面在用的（首页「影像」栏只放这些）。
  commons?: { files: number; used: number };
  // 视频（B站、YouTube、知乎视频）现在在不在网站上显示（后端的 config.json 的 videos.on_site）。
  videos_on_site?: boolean;
  // on_site：维基现在在不在网站上显示（后端的 config.json 的 mediawiki.on_site）。
  mediawiki?: { pages: number; categories: number; files: number; on_site?: boolean };
  // 这个站点的库里按主机名分开的访问数（预览站每次发布另有一个地址）。
  visits?: Record<string, { total: number; last_24h: number }>;
  // 对话框：机器人的用户名、绑定了没有（owner 是绑定的 Telegram 帐号的名字）、现在能不能用，这个站点的对话数、近 24 小时的消息数。
  chat?: { bot: string | null; bound: boolean; owner: string | null; ready: boolean; conversations: number; last_24h: number };
  jobs: Record<string, JobStatus>;
}

// 后端的运行状况（/v1/status）；够不着返回 null。
export async function adminStatus(runtime: Runtime): Promise<OgnbStatus | null> {
  const r = await backendFetch(runtime, '/v1/status');
  return r?.ok ? ((await r.json()) as OgnbStatus) : null;
}

// 人物页上的全部作品，带现在的代表作品标记；够不着返回 null。
export async function adminWorks(runtime: Runtime): Promise<DoubanWork[] | null> {
  const r = await backendFetch(runtime, '/v1/douban/works');
  return r?.ok ? ((await r.json()) as { items: DoubanWork[] }).items : null;
}

// 所有者豆瓣人物图库里的图（下载下来了的），给代表作品配图时从里面选；缩略图经 /admin/api/douban-photo/{id} 看。
export interface AdminPhoto {
  id: string;
  caption: string;
  width: number | null;
  height: number | null;
}

export async function adminPhotos(runtime: Runtime): Promise<AdminPhoto[] | null> {
  const r = await backendFetch(runtime, '/v1/douban/photos');
  return r?.ok ? ((await r.json()) as { items: AdminPhoto[] }).items : null;
}

// 保存代表作品和它们的展示信息（作品说明、配图、专站链接；键是作品的条目号，整个换掉）。成功返回 null，失败返回一句给人看的原因。
export async function adminSetFeatured(runtime: Runtime, ids: string[], showcase: Record<string, { intro: string; photo: string; link: string }>): Promise<string | null> {
  const r = await backendFetch(runtime, '/v1/admin/featured', { method: 'PUT', body: { ids, showcase } });
  if (r?.ok) return null;
  if (!r) return '连不上后端，或者还没配写接口的令牌';
  const body = (await r.json().catch(() => ({}))) as { error?: string; message?: string };
  return `后端拒绝了（${r.status} ${body.error ?? ''}${body.message ? `：${body.message}` : ''}）`;
}

// 「动态」Tab：所有者 WordPress 各站点和全部已发布的文章（新到旧），shown 是这个站点勾选了没有。
// 勾选了的才在网站上显示（所有者定的）：有文章页、在站点的文章列表里，进首页栏目的站点还进首页「动态」栏 WordPress 那一格的池子。
export interface AdminWordpressPost {
  site: string;
  id: number;
  title: string;
  excerpt: string;
  published_at: string | null;
  categories: string[];
  shown: boolean;
}

export interface AdminWordpress {
  // feed：这个站点勾选的文章进不进首页「动态」栏 WordPress 那一格的池子（后端的 wordpress.feed_sites）。
  // all_shown：这个站点的文章不用勾选、全部在网站上显示（后端的 wordpress.all_shown_sites），这样的站点不能勾。
  sites: { site: string; name: string; feed: boolean; all_shown: boolean }[];
  items: AdminWordpressPost[];
}

export async function adminWordpress(runtime: Runtime): Promise<AdminWordpress | null> {
  const r = await backendFetch(runtime, '/v1/admin/wordpress');
  return r?.ok ? ((await r.json()) as AdminWordpress) : null;
}

// 保存一个站点勾选的文章（这个站点的整个换掉，别的站点不动）。成功返回 null，失败返回一句给人看的原因。
export async function adminSetWordpressShown(runtime: Runtime, site: string, ids: number[]): Promise<string | null> {
  const r = await backendFetch(runtime, '/v1/admin/wordpress', { method: 'PUT', body: { site, ids } });
  return r?.ok ? null : refusal(r);
}

// 「动态」Tab 的公众号一页：全部文章（新到旧），shown 是这个站点勾选了没有。勾选了的才在首页「动态」栏公众号那一格的池子里（所有者定的）。
export interface AdminWechatArticle {
  id: string;
  title: string;
  author: string;
  digest: string;
  url: string;
  // 素材库里的图文只有最后修改时间。
  created_at: string | null;
  // 所有者填的发布日（YYYY-MM-DD，北京时间），没填是 null。
  published_on: string | null;
  shown: boolean;
}

export async function adminWechat(runtime: Runtime): Promise<AdminWechatArticle[] | null> {
  const r = await backendFetch(runtime, '/v1/admin/wechat');
  return r?.ok ? ((await r.json()) as { items: AdminWechatArticle[] }).items : null;
}

// 保存公众号这一页：勾选的文章和填的发布日（文章号 → YYYY-MM-DD），整个换掉。成功返回 null，失败返回一句给人看的原因。
export async function adminSetWechatShown(runtime: Runtime, ids: string[], dates: Record<string, string>): Promise<string | null> {
  const r = await backendFetch(runtime, '/v1/admin/wechat', { method: 'PUT', body: { ids, dates } });
  return r?.ok ? null : refusal(r);
}

// 「内容」的「兴趣」Tab：组织的全部公开仓库（最近推送过的在前），shown 是这个站点勾选了没有。勾选了的才在首页「兴趣」栏列出（所有者 2026-11-26 定的）。
export interface AdminGithubRepo extends GithubRepo {
  shown: boolean;
}

export async function adminGithub(runtime: Runtime): Promise<AdminGithubRepo[] | null> {
  const r = await backendFetch(runtime, '/v1/admin/github');
  return r?.ok ? ((await r.json()) as { items: AdminGithubRepo[] }).items : null;
}

// 保存「兴趣」Tab 勾选的仓库（仓库号），整个换掉。成功返回 null，失败返回一句给人看的原因。
export async function adminSetGithubShown(runtime: Runtime, ids: number[]): Promise<string | null> {
  const r = await backendFetch(runtime, '/v1/admin/github', { method: 'PUT', body: { ids } });
  return r?.ok ? null : refusal(r);
}

// 「统计」的「项目展示与点击」：每个项目在时间范围内被首页选中展示的次数，和进入详情的次数（后端的 /v1/admin/impressions，口径见 be/app/visits.py 的 impression_stats）。
export interface AdminImpressionItem {
  // 更细的类型 → 展示次数（知乎的哪个池子、书评还是影评……）。
  variants?: Record<string, number>;
  kind: string;
  id: string;
  label: string;
  href: string;
  impressions: number;
  // 其中「换一批」换出来的。
  refreshed: number;
  sessions: number;
  // 进入详情：这段时间里对 href 这个地址的访问数；其中来自首页的。
  visits: number;
  from_home: number;
}

// 换一批：每个按钮（scope：all 是 logo 整页，否则是栏目名）点了几次，和最近若干次各换出了哪些卡片。
export interface AdminRefreshes {
  refreshes: { scope: string; times: number; sessions: number }[];
  recent_refreshes: { at: string; scope: string; session: string; cards: { kind: string; variant: string; label: string; href: string }[] }[];
}

export async function adminImpressions(runtime: Runtime, host: string, days: number): Promise<({ items: AdminImpressionItem[]; total: number } & AdminRefreshes) | null> {
  const end = Date.now();
  const qs = new URLSearchParams({ selfHost: host, startTimestamp: new Date(end - days * 86400_000).toISOString(), endTimestamp: new Date(end).toISOString() });
  const r = await backendFetch(runtime, `/v1/admin/impressions?${qs}`);
  return r?.ok ? ((await r.json()) as { items: AdminImpressionItem[]; total: number } & AdminRefreshes) : null;
}

// 视频配对页：现有的对照表，和 B站、YouTube 两边现有的全部视频（新到旧）。
export interface AdminVideoPairs {
  pairs: { bilibili: string; youtube: string }[];
  bilibili: BiliVideo[];
  youtube: YtVideo[];
}

export async function adminVideoPairs(runtime: Runtime): Promise<AdminVideoPairs | null> {
  const r = await backendFetch(runtime, '/v1/admin/video-pairs');
  return r?.ok ? ((await r.json()) as AdminVideoPairs) : null;
}

// 保存对照表（整张换掉）。成功返回 null，失败返回一句给人看的原因。
export async function adminSetVideoPairs(runtime: Runtime, pairs: { bilibili: string; youtube: string }[]): Promise<string | null> {
  const r = await backendFetch(runtime, '/v1/admin/video-pairs', { method: 'PUT', body: { pairs } });
  if (r?.ok) return null;
  if (!r) return '连不上后端，或者还没配写接口的令牌';
  const body = (await r.json().catch(() => ({}))) as { error?: string; message?: string };
  return `后端拒绝了（${r.status} ${body.error ?? ''}${body.message ? `：${body.message}` : ''}）`;
}

// 后台「凭据」：抓取用到的凭据由抓取进程自己存（所有者 2026-11-04 定的，不经运维），后台经后端转问抓取进程。
// 只给每样凭据现在用的是哪来的（后台填的 / 运维 放的 / 没有）、什么时候设的、到期和续期时间，不含值。
export interface CredSource {
  source: 'admin' | 'file' | null;
  via?: 'paste' | 'qr' | 'refresh';
  set_at?: number;
  refreshed_at?: number;
  expires_at?: number | null;
  /** 到期时间是按签发时间推算的（知乎没发带到期的新 cookie 时） */
  expires_estimated?: boolean;
  account?: string;
}

export async function adminCreds(runtime: Runtime): Promise<Record<string, CredSource> | null> {
  const r = await backendFetch(runtime, '/v1/admin/creds');
  return r?.ok ? ((await r.json()) as Record<string, CredSource>) : null;
}

async function refusal(r: Response | null): Promise<string> {
  if (!r) return '连不上后端，或者还没配写接口的令牌';
  const body = (await r.json().catch(() => ({}))) as { error?: string; message?: string };
  if (body.error === 'crawler_unreachable' || body.error === 'crawler_not_ready') return '连不上抓取进程，过一会儿再试';
  return body.message || `后端拒绝了（${r.status} ${body.error ?? ''}）`;
}

// 填一样凭据（值只往里送，后端转给抓取进程存）。成功返回 null，失败返回一句给人看的原因。
export async function adminSetCred(runtime: Runtime, id: string, value: string): Promise<string | null> {
  const r = await backendFetch(runtime, `/v1/admin/creds/${encodeURIComponent(id)}`, { method: 'PUT', body: { value } });
  return r?.ok ? null : refusal(r);
}

// 要一个 B站登录二维码：成功返回 {id, url}（url 由页面画成二维码），失败返回原因。
export async function adminBiliLoginStart(runtime: Runtime): Promise<{ id: string; url: string } | string> {
  const r = await backendFetch(runtime, '/v1/admin/login/bilibili', { method: 'POST', body: {} });
  return r?.ok ? ((await r.json()) as { id: string; url: string }) : refusal(r);
}

// 绑定对话框的 Telegram 机器人：要一个一次性的绑定链接（t.me 上打开机器人、带着暗号），失败返回原因。
export async function adminTelegramPair(runtime: Runtime): Promise<{ bot: string; code: string; link: string; expires_at: number } | string> {
  const r = await backendFetch(runtime, '/v1/admin/telegram/pair', { method: 'POST', body: {} });
  return r?.ok ? ((await r.json()) as { bot: string; code: string; link: string; expires_at: number }) : refusal(r);
}

// 思想栏的知乎摘录（后台「思想」页）。state：ok 首页在放；gone 回答在知乎上删了或不公开了；not_found 原文里找不到这一段了；
// missing 数据源里没有这篇回答。后三种首页不放。
export type ThoughtState = 'ok' | 'gone' | 'not_found' | 'missing';

export interface AdminThought {
  id: string;
  answer: string;
  // 全文选录（整篇原文放进思想栏）；不是的就是摘一段。
  full: boolean;
  // 原文里的那一段（全文选录的是整篇原文），段落之间是换行。
  text: string;
  title: string;
  url: string;
  created_at: string | null;
  added_at: string | null;
  state: ThoughtState;
}

// 这个站点存着的全部摘录，按加进来的先后；够不着返回 null。
export async function adminThoughts(runtime: Runtime): Promise<AdminThought[] | null> {
  const r = await backendFetch(runtime, '/v1/admin/thoughts');
  return r?.ok ? ((await r.json()) as { items: AdminThought[] }).items : null;
}

// 保存摘录（整张换掉）：摘一段的带 text，全文选录的带 full: true。新加的、改过的由后端核对原文；成功返回 null，失败返回一句给人看的原因。
export type ThoughtInput = { answer: string; text: string } | { answer: string; full: true };

export async function adminSetThoughts(runtime: Runtime, items: ThoughtInput[]): Promise<string | null> {
  const r = await backendFetch(runtime, '/v1/admin/thoughts', { method: 'PUT', body: { items } });
  return r?.ok ? null : refusal(r);
}

// 按热度（热度 0 的不列）、按日期（新到旧）、随机拣选。
export type AdminAnswerOrder = 'hot' | 'newest' | 'random';

export interface AdminAnswerList {
  // picked：这个站点从它摘了几段（不算全文选录）；picked_full：是不是全文选录了。
  items: (ZhihuItem & { picked: number; picked_full: boolean })[];
  total: number;
  next_offset: number | null;
  // 热度的算法：各项互动数的权重（likes 赞同、favorites 收藏、comments 评论），在后端的设置里。
  hot_weights: Record<string, number>;
}

// 一页几篇（所有者定的）；随机拣选一次拣这么多。
export const ADMIN_ANSWERS_PAGE = 50;

// 知乎回答查询：知乎上还在的回答，q 按标题和正文找；随机拣选带 seed，同一个 seed 拣出来的是同一批。够不着返回 null。
export async function adminAnswers(runtime: Runtime, q: string, order: AdminAnswerOrder, offset: number, seed: string | null): Promise<AdminAnswerList | null> {
  const qs = new URLSearchParams({ order, offset: String(offset), limit: String(ADMIN_ANSWERS_PAGE) });
  if (q) qs.set('q', q);
  if (seed) qs.set('seed', seed);
  const r = await backendFetch(runtime, `/v1/admin/zhihu/answers?${qs}`);
  return r?.ok ? ((await r.json()) as AdminAnswerList) : null;
}

export interface AdminAnswerPage extends Omit<ZhihuItem, 'hot_score'> {
  // 原文的纯文本，一段一个；还没取到全文是 null。
  paragraphs: string[] | null;
  // 这个站点已经从这篇摘的几段（不算全文选录），和是不是已经全文选录了。
  excerpts: string[];
  full_picked: boolean;
  // 整篇几个字、能不能全文选录（有文字、不超过后端设置的字数上限 thoughts.max_chars）。
  full_chars: number;
  full_allowed: boolean;
}

// 一篇回答的原文；没有这篇返回 'missing'，够不着返回 null。
export async function adminAnswer(runtime: Runtime, answer: string): Promise<AdminAnswerPage | 'missing' | null> {
  const r = await backendFetch(runtime, `/v1/admin/zhihu/answers/${encodeURIComponent(answer)}`);
  if (r?.status === 404) return 'missing';
  return r?.ok ? ((await r.json()) as AdminAnswerPage) : null;
}

// 「统计」的「站外转发」：访问和展示转发给 Umami、GA4 的现状（后端的 forward.py），和 GA4 的衡量 ID、API secret（只往里送）。
export interface ForwardTarget {
  configured: boolean;
  since: number | null;
  pending: number;
  // 最近一轮的时间和错误（没错是空串）、最近一次发出去的时间、累计发了几条记录。
  at?: number;
  error?: string;
  last_sent_at?: number | null;
  total?: number;
}

export interface ForwardStatus {
  enabled: boolean;
  targets: {
    umami: ForwardTarget & { website: string };
    ga4: ForwardTarget & { measurement_id: string; set_at: number | null };
  };
}

export async function adminForward(runtime: Runtime): Promise<ForwardStatus | null> {
  const r = await backendFetch(runtime, '/v1/admin/forward');
  return r?.ok ? ((await r.json()) as ForwardStatus) : null;
}

export async function adminSetGa4(runtime: Runtime, measurementId: string, apiSecret: string): Promise<string | null> {
  const r = await backendFetch(runtime, '/v1/admin/forward', { method: 'PUT', body: { measurement_id: measurementId, api_secret: apiSecret } });
  return r?.ok ? null : refusal(r);
}

// 拿 GA4 的校验接口核一遍最近的数据：返回它挑出的毛病（空数组是格式没问题），没核成返回原因。
export async function adminCheckGa4(runtime: Runtime): Promise<string[] | string> {
  // 后端要等 Google 回应（两次请求，每次最多 analytics.timeout_seconds 秒），比取页面数据的默认超时长得多。
  const r = await backendFetch(runtime, '/v1/admin/forward/check', { method: 'POST', body: {} }, 25_000);
  return r?.ok ? ((await r.json()) as { messages: string[] }).messages : refusal(r);
}

// 秒数 → 时刻的文字，给 components/When.astro（页面上按浏览器时区显示）；没有是「—」。
export function isoTime(unixSeconds: number | null | undefined): string {
  return unixSeconds ? new Date(unixSeconds * 1000).toISOString() : '—';
}
