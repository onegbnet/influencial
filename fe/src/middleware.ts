import { resolveLang, translator } from './i18n/index';
import type { APIContext, MiddlewareNext } from 'astro';
import { defineMiddleware } from 'astro/middleware';
import { ADMIN_UNLOCK, LOCK_SCRIPT_HASH, adminLock, renderLock, sameOrigin } from './lib/admin';
import { JSDELIVR_ORIGINS } from './lib/cdn';
import { backendFetch } from './lib/backend';
import { isPreviewHost } from './lib/seo';
import { HUB_PATHS, isHubHost, movedRedirect } from './lib/hub';
import { shouldRecord, visitPayload } from './lib/visit';

// Cloudflare Pages 的 public/_headers 只对"静态资源"响应生效；这个站几乎所有路径
// 都要现选随机内容、经 Worker 处理（见 astro.config.mjs 的 output: 'server'），
// 不走静态资源那条路径，所以 _headers 里写的规则对这些页面根本不适用——
// 实测过：curl 拉 dev 分支的 CSP 头是空的，才发现这件事。
// public/_headers 仍然保留，给真正的静态资源（如 /_astro/* 下的构建产物）兜底。
// extraScript：只给某个响应额外放行的脚本（锁页那段内联脚本的哈希）；forms：后台的表单要能提交回本站；
// cdnFetch：后台统计页的世界地图要从 jsDelivr 取地图数据（fetch）。
function csp({ extraScript = '', forms = false, cdnFetch = false } = {}): string {
  return [
  "default-src 'none'",
  // 照片页播放自己的视频（/clip/{号}.mp4）。
  "media-src 'self'",
  // jsDelivr（大陆访客走它的镜像，两个主机见 lib/cdn.ts）：ccs 浏览器模块的脚本（明暗切换、右侧浮动菜单、横滑行箭头）
  // 从这里按 ccs-pin.json 锁定的 SHA 加载（见 README「ccs 依赖」）；相册页、照片页浮层用的 PhotoSwipe 也从这里按固定版本加载
  // （public/media-lightbox.js），后台统计页的画图库也是。'self' 是给 public/ 下自己写的
  // 静态脚本用的（跳转页的自动跳转，见 pages/to.astro）——这个站全是 SSR、没有
  // 客户端框架组件要 hydrate，Astro 会把本地写的内联 <script> 直接嵌进渲染出
  // 的 HTML，而这里没开 'unsafe-inline'，那样的内联脚本会被浏览器挡掉，
  // 所以本地脚本一律写成 public/ 下的静态文件、外链加载。没有其它口子：
  // 本站能执行的脚本只有这个外部 CDN 固定版本，和同源的静态文件。
  `script-src https://static.cloudflareinsights.com ${JSDELIVR_ORIGINS} 'self'${extraScript ? ` ${extraScript}` : ''}`,
  `connect-src 'self' https://cloudflareinsights.com${cdnFetch ? ` ${JSDELIVR_ORIGINS}` : ''}`,
  // 'self' 给 Astro 拆出来的同源样式表用：页面样式大到一定程度时，构建会把跨页共用的样式
  // （Base.astro 里 is:global 那一大块）拆成独立的 /_astro/*.css，用 <link rel="stylesheet"> 引入。
  // 只写 'unsafe-inline' 挡不住这类外链样式表，浏览器控制台会报
  //   Loading the stylesheet '…/_astro/xxx.css' violates "style-src 'unsafe-inline'"
  // 本地 astro build 不报错、CSP 头看着也正常，只在样式被拆成文件时才出现。
  // 样式表是同源产物（就在本站 /_astro/ 下），'self' 收得住，不算放宽给别人。
  // jsDelivr 只给相册页浮层 PhotoSwipe 自带的样式表（跟它的脚本同一个固定版本）。
  `style-src 'unsafe-inline' 'self' ${JSDELIVR_ORIGINS}`,
  // jsDelivr：图标（lib/icons.ts）当 CSS 蒙版引用，归 img-src 管。
  `img-src 'self' data: ${JSDELIVR_ORIGINS}`,
  // 视频页的播放器：B站、YouTube 的官方嵌入（pages/video/[...path].astro）。B站的播放页在手机上会自己换成
  // www.bilibili.com/blackboard/ 下面的手机版播放器，只放行这一段路径。
  "frame-src https://player.bilibili.com https://www.bilibili.com/blackboard/ https://www.youtube-nocookie.com",
  "base-uri 'none'",
  // 首页没有表单；后台（/admin）的设置页要把表单提交回本站。
  `form-action ${forms ? "'self'" : "'none'"}`,
  "frame-ancestors 'none'",
  ].join('; ');
}
const CSP = csp();
const ADMIN_CSP = csp({ forms: true, cdnFetch: true });
const LOCK_CSP = csp({ extraScript: LOCK_SCRIPT_HASH });


// 后台页面挪进「内容」下按栏目分的 Tab 之后，书签和开着的页面里还有旧地址：过了门锁就 308 过去（表单提交也照样转过去）。
// 「设置」以后放全站的系统设置，有了那一页就把 /admin/settings 从这里去掉。
const ADMIN_MOVED: Record<string, string> = {
  '/admin/thoughts': '/admin/content/thoughts',
  '/admin/videos': '/admin/content/media',
  '/admin/settings': '/admin/content/works',
};

// 后台（/admin…）：先过 ccs 的门锁（见 lib/admin.ts）。解锁地址交给锁模块核口令、发 cookie；
// 没解锁就给锁页；解锁了才往下渲染后台页面。写请求只收本站页面发来的。后台的响应都不缓存、不进搜索引擎。
async function serveAdmin(context: APIContext, next: MiddlewareNext): Promise<Response> {
  const { request, url } = context;
  const env = (context.locals.runtime?.env ?? {}) as Record<string, string | undefined>;
  let response: Response;
  let policy = ADMIN_CSP;
  if (request.method !== 'GET' && request.method !== 'HEAD' && !sameOrigin(request, url.origin)) {
    response = new Response('只收本站页面发来的请求\n', { status: 403, headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
  } else if (url.pathname === ADMIN_UNLOCK) {
    response = request.method === 'POST' ? await adminLock.handleUnlock(request, env) : new Response(null, { status: 405 });
  } else if (!(await adminLock.isAuthorized(request, env))) {
    response = renderLock(request, context.locals.runtime?.cf);
    policy = LOCK_CSP;
  } else if (ADMIN_MOVED[url.pathname]) {
    response = new Response(null, { status: 308, headers: { Location: ADMIN_MOVED[url.pathname] + url.search } });
  } else {
    response = await next();
  }
  response = new Response(response.body, response);
  response.headers.set('Content-Security-Policy', policy);
  response.headers.set('Cache-Control', 'no-store');
  response.headers.set('X-Robots-Tag', 'noindex, nofollow');
  return response;
}

const isAdmin = (pathname: string) => pathname === '/admin' || pathname.startsWith('/admin/');

// 联邦中枢（lib/hub.ts）：跟各站同一套前端，按主机名分。这个域名以前的旧地址跳走；/ 换成中枢首页（pages/hub.astro）；
// 只有 HUB_PATHS 那几个地址，网站的页面、后台、接口在中枢上一律 404。中枢的访问不进统计（还没有中枢自己的统计）。
async function serveHub(context: APIContext, next: MiddlewareNext): Promise<Response> {
  const { url } = context;
  const moved = movedRedirect(url);
  if (moved) return new Response(null, { status: 301, headers: { Location: moved } });
  if (!HUB_PATHS.includes(url.pathname)) return new Response(null, { status: 404 });
  context.locals.hub = true;
  const response = url.pathname === '/' ? await next('/hub') : await next();
  response.headers.set('Content-Security-Policy', CSP);
  if ((response.headers.get('Content-Type') ?? '').includes('text/html')) response.headers.set('Vary', 'Accept-Language, Cookie');
  return response;
}

export const onRequest = defineMiddleware(async (context, next) => {
  const { pathname } = context.url;
  // 后台只有所有者用，固定中文。
  context.locals.lang = isAdmin(pathname) ? 'zh-cn' : resolveLang(context.cookies.get('lang')?.value, context.request.headers.get('Accept-Language'));
  context.locals.t = translator(context.locals.lang);
  if (isHubHost(context.url.hostname)) return withCommonHeaders(await serveHub(context, next), context.url);
  if (isAdmin(pathname)) return withCommonHeaders(await serveAdmin(context, next), context.url);
  // 访问统计（lib/visit.ts）：先定好这次访问的编号交给页面（页面上的统计脚本带着它回报），页面成功送出去以后再记下这一条；
  // 放进 waitUntil，不拖慢页面，后端够不着就丢掉这一条。
  const record = shouldRecord(context.request, context.url);
  if (record) context.locals.visitId = crypto.randomUUID();
  const response = await next();
  // 首页把这次访问跟展示一起发了（pages/index.astro），这里就不再记。
  const isPage = response.status === 200 && (response.headers.get('Content-Type') ?? '').includes('text/html');
  if (record && !context.locals.visitSent && (isPage || context.locals.countRedirect)) {
    const runtime = context.locals.runtime;
    const p = backendFetch(runtime, '/v1/admin/visits', {
      method: 'POST',
      body: visitPayload(context.locals.visitId!, context.request, context.url, runtime?.cf as never),
    });
    if (runtime?.ctx) runtime.ctx.waitUntil(p);
    else await p;
  }
  response.headers.set('Content-Security-Policy', CSP);
  // 页面文字跟着访客的语言走。
  if ((response.headers.get('Content-Type') ?? '').includes('text/html')) response.headers.set('Vary', 'Accept-Language, Cookie');
  return withCommonHeaders(response, context.url);
});

// 预览站（*.pages.dev）的每个响应都不给搜索引擎收录（所有者定的，lib/seo.ts）；静态文件那边见 public/_headers。
function withCommonHeaders(response: Response, url: URL): Response {
  response.headers.set('X-Content-Type-Options', 'nosniff');
  response.headers.set('Referrer-Policy', 'strict-origin-when-cross-origin');
  if (isPreviewHost(url.hostname)) response.headers.set('X-Robots-Tag', 'noindex, nofollow');
  return response;
}
