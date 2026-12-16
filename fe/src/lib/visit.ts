// 访问统计的前端一半（后端在 ognb 的 visits.py，后台的统计页看结果）。所有者定的「两种都要」：
// - 渲染页面时就记一条（middleware.ts 用这里的函数判断、拼好，交给 ognb 的 POST /v1/admin/visits）：
//   页面上的统计脚本被广告拦截挡掉也照样有；
// - 页面上的统计脚本（public/visit.js）带着这一条的编号回报屏幕宽度、触屏点数、是否自动化浏览器、标题和停留时长，
//   经 /api/visit 补进同一条，不另记一条——脚本没被挡时不会重复计数。
// 访客信息照 logflare 的统计全存（所有者定的），包括原始 IP 和 Cloudflare 给的地理位置、运营商。

// 首页就地换一批的请求头：值是这一页自己的访问编号（refreshVisitId）。
export const REFRESH_HEADER = 'X-Home-Refresh';

// 这台设备不进统计（所有者自己的手机、电脑）：后台统计页上开关，存在这个 cookie 里。
export const SKIP_COOKIE = 'ogn_no_stats';

// 明显的爬虫、命令行工具、监控探针按 UA 先挡掉（它们大多不跑脚本，靠脚本认不出来）。
const BOT_UA = /bot|crawl|spider|slurp|archiver|facebookexternalhit|embedly|preview|curl|wget|python|httpx|go-http|java\/|okhttp|axios|node-fetch|headless|lighthouse|pingdom|uptime|monitor|scanner|^$/i;

export function isBotUA(ua: string): boolean {
  return BOT_UA.test(ua.trim());
}

// 记不记这次请求：只记主站的页面（GET、不是后台/接口/图片代理），不记预取、不记爬虫、不记标了不统计的设备。
// /image/、/img/ 下面全是图片：Flickr 的裸图 /image/{id}、/image/{id}/{尺寸}，豆瓣封面、B站封面、YouTube 缩略图、知乎视频封面的代理 /img/douban/…、/img/bilibili/…、/img/youtube/…、/img/zhihu/…，
// 文章和维基条目正文里的图 /img/wp/…、/img/mw/…。
export function shouldRecord(request: Request, url: URL): boolean {
  // 首页点 logo 或某一栏的「更多」就地换一批发的请求（public/home-refresh.js）不是新的访问，不记。
  return !request.headers.has(REFRESH_HEADER) && recordable(request, url);
}

// 这个请求本身够不够格进统计（不管是不是「换一批」）：只记主站的页面、GET，不记预取、爬虫、标了不统计的设备。
function recordable(request: Request, url: URL): boolean {
  if (request.method !== 'GET') return false;
  const p = url.pathname;
  if (p === '/admin' || p.startsWith('/admin/') || p.startsWith('/api/') || p.startsWith('/img/') || p.startsWith('/image/') || p.startsWith('/_')) return false;
  // 结尾像扩展名的当静态文件；跳转链接和维基条目的最后一段本来就可能带点（坐标、协议版本号、仓库名、标题），不算。
  if (/\.[a-z0-9]+$/i.test(p) && !p.startsWith('/to/') && !p.startsWith('/wiki/')) return false;
  const purpose = request.headers.get('Sec-Purpose') ?? request.headers.get('Purpose') ?? '';
  if (/prefetch|prerender/i.test(purpose)) return false;
  if (new RegExp(`(?:^|;\\s*)${SKIP_COOKIE}=1(?:;|$)`).test(request.headers.get('Cookie') ?? '')) return false;
  return !isBotUA(request.headers.get('User-Agent') ?? '');
}

interface Geo {
  country?: string; region?: string; city?: string; timezone?: string; asn?: number; asOrganization?: string;
  colo?: string; latitude?: string; longitude?: string;
}

// 交给 ognb 的这一条（POST /v1/admin/visits 的请求体）。cf 是 Cloudflare 随请求给的地理信息。
export function visitPayload(id: string, request: Request, url: URL, cf: Geo | undefined) {
  const h = request.headers;
  return {
    id,
    // 统计只看后台所在的那个主机名（预览站每次发布另有一个地址；预览站和正式站本来就各写各的库，ognb 按令牌分）。
    host: url.hostname,
    path: url.pathname,
    query: url.search,
    referrer: h.get('Referer') ?? '',
    ip: h.get('CF-Connecting-IP') ?? '',
    ua: h.get('User-Agent') ?? '',
    language: h.get('Accept-Language') ?? '',
    cf: cf ? {
      country: cf.country, region: cf.region, city: cf.city, timezone: cf.timezone, asn: cf.asn,
      asOrganization: cf.asOrganization, colo: cf.colo, latitude: cf.latitude, longitude: cf.longitude,
    } : {},
  };
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// 页面脚本回报的（/api/visit 收到的）→ 补进 ognb 的那一条。只转认得的字段，编号不对就不转。
export function enrichBody(raw: unknown): { id: string; body: Record<string, number | string> } | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.id !== 'string' || !UUID.test(r.id)) return null;
  const body: Record<string, number | string> = {};
  for (const k of ['s', 'tp', 'b', 'd'] as const) {
    if (typeof r[k] === 'number' && Number.isFinite(r[k])) body[k] = Math.round(r[k] as number);
  }
  if (typeof r.t === 'string') body.t = r.t.slice(0, 300);
  return Object.keys(body).length ? { id: r.id.toLowerCase(), body } : null;
}

// ---- 展示统计（所有者 2026-11-24 要的）：首页每次选中展示一个项目记一次，点进详情是访问统计里那一页的访问。 ----
// 记在首页那次访问名下：正常打开首页就是这次访问的编号（middleware.ts 定的 locals.visitId）；「换一批」就地换出来的没有新的访问，
// 带着页面自己的访问编号（REFRESH_HEADER 头），这一批记在原来那次访问名下（同样过爬虫、预取、标了不统计的设备这几关）。
// 爬虫在 ognb 统计时按那次访问有没有被页面脚本认出是自动化浏览器排除。
export interface ImpressionItem {
  kind: string;
  id: string;
  label: string;
  href: string;
  // 卡片在首页哪一栏；更细的类型（知乎的哪个池子、书评还是影评、单图组图……），没有就不给。
  section?: string;
  variant?: string;
}

export function impressionVisit(request: Request, url: URL, visitId: string | undefined): { visit: string; via: 'load' | 'refresh' } | null {
  if (visitId) return { visit: visitId, via: 'load' };
  const h = request.headers.get(REFRESH_HEADER) ?? '';
  return UUID.test(h) && recordable(request, url) ? { visit: h.toLowerCase(), via: 'refresh' } : null;
}

// 交给 ognb 的 POST /v1/admin/impressions 的请求体；一次最多 100 个项目（ognb 的上限，首页一屏远不到）。
// scope 是换一批换的哪里（all 或栏目名），只有 refresh 给；record 是首页这次访问本身（visitPayload），打开首页时跟展示一起记。
export function impressionPayload(visit: string, via: 'load' | 'refresh', host: string, items: ImpressionItem[],
  more: { scope?: string; record?: ReturnType<typeof visitPayload> } = {}) {
  return {
    visit_id: visit,
    host,
    via,
    ...(more.scope ? { scope: more.scope } : {}),
    ...(more.record ? { visit: more.record } : {}),
    items: items.slice(0, 100).map((i) => ({
      kind: i.kind, id: String(i.id), label: i.label.replace(/\s+/g, ' ').trim().slice(0, 120), href: i.href,
      section: i.section ?? '', variant: i.variant ?? '',
    })),
  };
}
