// 首页上去站外的链接一律写成本站的 /to/{去向}/{类型}/{id}，不直接写外站地址；真实地址只在这里拼。
// 跳转页（pages/to/[...path].astro）照下面的表查出去处，显示 logo 加「正在去往<栏目>」，页面自己跳过去。
// 只有知乎回答要问一下 ognb：选进思想的回答不在动态栏放（所有者定的），两栏点的都是同一个 /to/zhihu/answer/{号}，栏目按它现在在哪一栏算。
// 跳转页是本站的普通页面，跟首页一样进访问统计：点了哪张卡片就是访问了哪个 /to/… 页面。
// 改这张表就对所有已经发出去的链接生效。新接一个平台或一种内容类型，就在 ROUTES 里加一项。

import { mapUrl } from './geo.ts';
import instance from './instance.ts';

export const TO_PATH = '/to';

// 首页的五个栏目。跳转页上「正在去往」后面的链接文字就是条目所在的栏目。
export type Section = '思想' | '动态' | '影像' | '作品' | '兴趣';

export interface Destination {
  target: string;
  section: Section;
  // 不显示跳转页、服务端直接 302 过去（照片页的「拍摄地点」和 CC 协议图标，所有者定的），访问统计照记。
  direct?: boolean;
}

const DIGITS = /^\d+$/;
// 地图上的一个点：纬度,经度（GPS 坐标）。
const LATLON = /^-?(?:[0-8]?\d|90)(?:\.\d{1,6})?,-?(?:1[0-7]\d|180|\d{1,2})(?:\.\d{1,6})?$/;
// 微博的 bid（base62）。
const BASE62 = /^[0-9A-Za-z]+$/;
// B站的视频号、合集和系列（本站记成 ss<合集号>、sr<系列号>），YouTube 的视频号。
const BVID = /^BV[0-9A-Za-z]{10}$/;
const BILI_LIST = /^s[sr]\d+$/;
const YTID = /^[0-9A-Za-z_-]{11}$/;
// Instagram 帖子地址里的 shortcode。
const SHORTCODE = /^[A-Za-z0-9_-]{10,14}$/;
// Wikipedia 的语言版本（en、zh、zh-classical、simple…）：只能是字母和 -，拼进 {语言}.wikipedia.org，不会跳到别的域名。条目标题：不含控制字符。
const WIKIPEDIA_LANG = /^[a-z][a-z-]{1,15}$/;
const WIKIPEDIA_TITLE = /^[^\u0000-\u001f\u007f]{1,300}$/;
// 公众号文章：原文地址 mp.weixin.qq.com/s?__biz=…&mid=…&idx=…&sn=… 里的四个参数，用 ~ 连起来（wechatToId）。
const WECHAT_ID = /^[A-Za-z0-9_=-]+~\d+~\d+~[0-9a-f]{32}$/;
// 站长的 B站 UID：合集、系列的页面在他的空间底下。
const BILIBILI_MID = instance.accounts.bilibiliMid;
// GitHub 的仓库名（字母数字和 . _ -，不能是 . 或 ..），仓库在站长的组织底下。
const REPO_NAME = /^(?!\.\.?$)[A-Za-z0-9._-]{1,100}$/;
// GitHub 的账号、组织名（字母数字和不在头尾、不连着的 -）。
const GITHUB_LOGIN = /^[A-Za-z0-9](?:-?[A-Za-z0-9]){0,38}$/;
export const GITHUB_ORG = instance.accounts.githubOrg;
// 站长的豆瓣人物号，首页「作品」栏的「更多」去他的人物页。
export const DOUBAN_PERSONAGE = instance.accounts.doubanPersonage;

interface Route {
  dest: string;
  // 没有类型之分的平台（微博）不写，链接就是 /{去向}/{id}。写成正则的，类型这一段本身是个变量（Wikipedia 的语言版本），target 的第二个参数收到它。
  type?: string | RegExp;
  id: RegExp;
  section: Section;
  target: (id: string, type?: string) => string;
  direct?: boolean;
}

const ROUTES: Route[] = [
  { dest: 'zhihu', type: 'answer', id: DIGITS, section: '动态', target: (id) => `https://www.zhihu.com/answer/${id}` },
  { dest: 'zhihu', type: 'article', id: DIGITS, section: '动态', target: (id) => `https://zhuanlan.zhihu.com/p/${id}` },
  { dest: 'zhihu', type: 'pin', id: DIGITS, section: '动态', target: (id) => `https://www.zhihu.com/pin/${id}` },
  // 知乎视频在「影像」栏（所有者定的），点了直接去知乎看。
  { dest: 'zhihu', type: 'zvideo', id: DIGITS, section: '影像', target: (id) => `https://www.zhihu.com/zvideo/${id}` },
  { dest: 'zhihu', type: 'question', id: DIGITS, section: '动态', target: (id) => `https://www.zhihu.com/question/${id}` },
  // 思想栏里从知乎回答摘的一段（所有者在后台挑的），去的是那篇回答；号是回答号。
  { dest: 'weibo', id: BASE62, section: '思想', target: (id) => `https://m.weibo.cn/status/${id}` },
  { dest: 'douban', type: 'book', id: DIGITS, section: '作品', target: (id) => `https://book.douban.com/subject/${id}/` },
  // 豆瓣人物页（首页「作品」栏的「更多」，所有者 2026-11-27 要的）。
  { dest: 'douban', type: 'personage', id: DIGITS, section: '作品', target: (id) => `https://www.douban.com/personage/${id}/` },
  // 书评、影评、乐评共用一个评论号空间，www 会按类型 302 到 book / movie / music 子域。
  { dest: 'douban', type: 'review', id: DIGITS, section: '动态', target: (id) => `https://www.douban.com/review/${id}/` },
  // Flickr 按照片号找页面的地址，不用知道用户号，Flickr 会跳到照片页；照片和视频都是这个。
  { dest: 'flickr', type: 'photo', id: DIGITS, section: '影像', target: (id) => `https://www.flickr.com/photo.gne?id=${id}` },
  // 相册：Flickr 的短链 flic.kr/s/{base58 的相册号}，同样不用知道用户号，会跳到相册页。
  { dest: 'flickr', type: 'album', id: DIGITS, section: '影像', target: (id) => `https://flic.kr/s/${flickrBase58(id)}` },
  // Instagram 的帖子（照片、视频、轮播）：/p/{shortcode}/，视频帖 Instagram 自己会跳到 /reel/。大陆访客看不到 Instagram，页面不会给他们这个链接。
  { dest: 'instagram', type: 'post', id: SHORTCODE, section: '影像', target: (id) => `https://www.instagram.com/p/${id}/` },
  // 所有者在 Wikimedia Commons 上传的图片、视频正在被用着的 Wikipedia 条目页（首页「影像」栏，仅供海外，所有者 2026-12-06 要的）：/to/wikipedia/{语言版本}/{条目标题}。
  { dest: 'wikipedia', type: WIKIPEDIA_LANG, id: WIKIPEDIA_TITLE, section: '影像',
    target: (id, lang) => `https://${lang}.wikipedia.org/wiki/${encodeURIComponent(id.replace(/ /g, '_')).replace(/%3A/gi, ':').replace(/%2F/gi, '/')}` },
  // 公众号文章：直接去腾讯那边看（所有者定的，本站不显示正文），地址由 id 里的四个参数拼回来。
  { dest: 'wechat', type: 'article', id: WECHAT_ID, section: '动态', target: (id) => {
    const [biz, mid, idx, sn] = id.split('~');
    return `https://mp.weixin.qq.com/s?__biz=${biz}&mid=${mid}&idx=${idx}&sn=${sn}#wechat_redirect`;
  } },
  { dest: 'bilibili', type: 'video', id: BVID, section: '影像', target: (id) => `https://www.bilibili.com/video/${id}` },
  { dest: 'bilibili', type: 'list', id: BILI_LIST, section: '影像',
    target: (id) => `https://space.bilibili.com/${BILIBILI_MID}/lists/${id.slice(2)}?type=${id.startsWith('ss') ? 'season' : 'series'}` },
  { dest: 'youtube', type: 'video', id: YTID, section: '影像', target: (id) => `https://www.youtube.com/watch?v=${id}` },
  // 照片页上的「拍摄地点」，去地图（境内的点在 mapUrl 里换成地图用的坐标）；授权协议，去 Creative Commons 的协议页。
  { dest: 'map', type: 'point', id: LATLON, section: '影像', direct: true, target: (id) => mapUrl(...(id.split(',').map(Number) as [number, number])) },
  { dest: 'cc', type: 'license', id: /^by-sa-4\.0$/, section: '影像', direct: true, target: () => 'https://creativecommons.org/licenses/by-sa/4.0/' },
  // 「兴趣」栏列的 GitHub 仓库，去 GitHub 上的仓库页。
  { dest: 'github', type: 'repo', id: REPO_NAME, section: '兴趣', target: (id) => `https://github.com/${GITHUB_ORG}/${id}` },
  // GitHub 上的组织（或账号）主页（首页「兴趣」栏的「更多」去站长的组织，所有者 2026-11-27 要的）。
  { dest: 'github', type: 'org', id: GITHUB_LOGIN, section: '兴趣', target: (id) => `https://github.com/${id}` },
];

// Flickr 短链用的 base58（字母表去掉了 0 O I l）。相册号有 17 位，超出 Number 的精度，用 BigInt 算。
const BASE58 = '123456789abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ';
export function flickrBase58(id: string): string {
  let n = BigInt(id);
  let out = '';
  while (n > 0n) {
    out = BASE58[Number(n % 58n)] + out;
    n /= 58n;
  }
  return out;
}

// 首页上用的链接，参数就是路径的各段：toLink('zhihu', 'answer', id)、toLink('weibo', id)。
// 写成相对路径，预览站上点出去的也落在预览站自己的跳转页上，统计跟着站点分开。
export function toLink(...parts: string[]): string {
  return `${TO_PATH}/${parts.map(encodeURIComponent).join('/')}`;
}

function match(pathname: string): { route: Route; id: string; type?: string } | null {
  let parts: string[];
  try {
    // 公众号的 id 里有 =，toLink 编码成了 %3D。
    parts = pathname.split('/').filter(Boolean).map(decodeURIComponent);
  } catch {
    return null;
  }
  if (parts.shift() !== TO_PATH.slice(1)) return null;
  const id = parts[parts.length - 1];
  const [dest, type] = parts.length === 2 ? [parts[0], undefined] : parts.length === 3 ? [parts[0], parts[1]] : [];
  const route = ROUTES.find((r) => r.dest === dest && (r.type instanceof RegExp ? type !== undefined && r.type.test(type) : r.type === type));
  return route && route.id.test(id) ? { route, id, type } : null;
}

// 跳转页的路径 /to/… → 去处；不在 /to 下、去向或类型不认识、id 格式不对，都返回 null。
export function resolveTo(pathname: string): Destination | null {
  const m = match(pathname);
  return m ? { target: m.route.target(m.id, m.type), section: m.route.section, ...(m.route.direct ? { direct: true } : {}) } : null;
}

// 路径是去一部作品的专站的（/to/work/{条目号}）：给条目号，由跳转页向 ognb 要所有者填的地址；别的返回 null。
export function workSiteId(pathname: string): string | null {
  const m = /^\/to\/work\/(\d{1,20})\/?$/.exec(pathname);
  return m ? m[1] : null;
}

// 路径是去一篇知乎回答的，给回答号（跳转页拿它去看这篇在不在思想栏）；别的返回 null。
export function zhihuAnswerOf(pathname: string): string | null {
  const m = match(pathname);
  return m && m.route.dest === 'zhihu' && m.route.type === 'answer' ? m.id : null;
}
