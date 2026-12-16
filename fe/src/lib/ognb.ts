// 从 ognb（后端数据源）取数据，接口约定见 be/README.md「API」。
//
// ognb 跑在所有者家里的宽带上，够不着是会发生的事，所以取回来的随机池放进边缘缓存：
// 10 分钟内直接用（后台勾选这类小数据是 1 分钟，见 FRESH_ADMIN_MS）；过了新鲜期去 ognb 换一批，换不到就接着用旧的；连旧的都没有就返回空数组，
// 由页面决定不显示这一栏——不拿占位数据冒充真实内容。
// 令牌 OGNB_API_TOKEN 是 Pages 项目的 secret（运维 放的）；OGNB_API_BASE 只给本地调试指到别的地址。

import { staleOnError, keepForever } from '../../../../ccs/mjs/runtime/edge-cache.mjs';
import { mediaSource, FLICKR_IMG_SIZES, type ImageSizeParam, defaultImgSize, FLICKR_DEFAULT_IMG_SIZE, type FlickrImgSize } from './media.ts';
import instance from './instance.ts';

const DEFAULT_BASE = instance.api;
const FRESH_MS = 10 * 60 * 1000;
// 所有者在后台改的、数据又很小的东西（WordPress 和公众号勾选的文章、思想栏的知乎摘录、代表作品、视频配对）：保存以后想马上在首页看到，
// 新鲜期只有 1 分钟；随机抽样的大池子（Flickr、知乎、豆瓣评论……）不是手动改的，还是 10 分钟，少去问 ognb。
const FRESH_ADMIN_MS = 60 * 1000;
// 旧池子在缓存里最多留多久：ognb 断得再久，这段时间里页面也还有东西可显示。
const KEEP_SECONDS = 7 * 24 * 3600;
const TIMEOUT_MS = 2500;

export type ZhihuType = 'answer' | 'article' | 'pin' | 'zvideo' | 'question';

export interface ZhihuItem {
  id: string;
  type: ZhihuType;
  url: string;
  title: string;
  summary: string;
  created_at: string;
  like_count: number;
  comment_count: number;
  favorite_count: number;
  has_body: boolean;
  gone: boolean;
  // 按 ognb 当前权重算的「最火」分数。
  hot_score: number;
}

type Runtime = App.Locals['runtime'] | undefined;

// 三个池子：最新（最近 days 天内发布的）、最火（「最火」分数前 top 名，分数的权重在 ognb 的 config.json）、
// 随机（全部里随机抽的样本）。
export type PoolKind = 'latest' | 'hot' | 'random';

// 思想栏的知乎摘录：所有者在后台从知乎回答里手动摘的，每条是原文里连续的一段（ognb 保存时核过一字不差）或整篇（全文选录），
// 只给现在能放的（回答还在、原文里还找得到这一段）。跳转页按它判断一篇回答现在算在思想栏还是动态栏（首页挑哪条在后端）。
export interface ZhihuThought {
  // 回答的条目号，跟 ZhihuItem.id 一样是 "answer:<回答号>"。
  id: string;
  answer: string;
  // 全文选录的（整篇原文），不是的是摘一段。
  full: boolean;
  // 原文里的那一段（全文选录的是整篇），段落之间是换行。
  text: string;
  title: string;
  url: string;
  created_at: string;
}

export function zhihuThoughts(runtime: Runtime, origin: string): Promise<ZhihuThought[]> {
  return cachedItems<ZhihuThought>(runtime, origin, '/v1/thoughts/zhihu', 'thoughts-zhihu', FRESH_ADMIN_MS);
}

export type DoubanReviewKind = 'book' | 'movie' | 'music';

export const DOUBAN_REVIEW_LABEL: Record<DoubanReviewKind, string> = { book: '书评', movie: '影评', music: '乐评' };

// 影像栏卡片上标的内容类型：照片、视频、相册（Flickr），合集（B站的合集和系列）。
// Instagram 分三类（所有者 2026-11-24 定的）：单图、组图（轮播）、视频（Reels 和老的视频帖都算视频）。
export type MediaKind = 'photo' | 'video' | 'album' | 'collection' | 'albumCollection' | 'upperCollection' | 'single' | 'carousel';
export const MEDIA_KIND_LABEL: Record<MediaKind, string> = { photo: '照片', video: '视频', album: '相册', collection: '合集', albumCollection: '相册合集', upperCollection: '上级合集', single: '单图', carousel: '组图' };

export interface DoubanShowcase {
  intro: string;
  link: string;
  // caption 是题注：所有者在豆瓣人物图库里给这张图填的标题。
  photo: { id: string; width: number; height: number; caption: string } | null;
}

export interface DoubanWork {
  // 豆瓣条目号。
  id: string;
  title: string;
  // 出版年份，豆瓣没填就是空串。
  year: string;
  url: string;
  // 封面在豆瓣图床上的文件名；ognb 还没下载到就是 null。
  cover: string | null;
  // 封面的像素尺寸，页面按它先占好位置，图还没加载时卡片宽度就是对的。
  cover_width: number | null;
  cover_height: number | null;
  // 所有者指定的代表作品（后台「作品」Tab 里勾选的，各站点各勾各的），可以几部。
  featured: boolean;
  // 所有者在后台给这部作品填的展示信息（2026-11-25 要的）：intro 作品说明（填了就代替豆瓣上的简介）、photo 配图（豆瓣人物图库里选的一张）、
  // link 作品专站链接（可空）。没填的是空串、null。
  showcase: DoubanShowcase;
  // 下面是豆瓣单本书接口给的详细信息，ognb 还没取到时是空串、空列表。
  subtitle: string;
  authors: string[];
  translators: string[];
  press: string;
  pubdate: string;
  pages: string;
  // 简介，段落之间是换行。
  intro: string;
}

// 所有者豆瓣人物页上关联的全部图书作品，按出版时间新到旧（「作品」栏用）。
export function doubanWorks(runtime: Runtime, origin: string): Promise<DoubanWork[]> {
  return cachedItems<DoubanWork>(runtime, origin, '/v1/douban/works', 'douban-works', FRESH_ADMIN_MS);
}

// Flickr 的尺寸，用 Flickr「全部尺寸」页的字母（见 lib/media.ts 的 FLICKR_IMG_SIZES）；ognb 只取到 k，另有原图 o。
export type FlickrSize = 'sq' | 'q' | 't' | 's' | 'n' | 'w' | 'm' | 'z' | 'c' | 'l' | 'h' | 'k' | 'o';

export interface FlickrPhoto {
  // Flickr 的照片号。
  id: string;
  title: string;
  description: string;
  media: 'photo' | 'video';
  // 相机本地时间的 YYYY-MM-DD HH:MM:SS，Flickr 不给时区；没有就是空串。
  date_taken: string;
  uploaded_at: string;
  updated_at: string;
  tags: string[];
  // 各尺寸的地址（live.staticflickr.com 上的公开文件）和像素尺寸，Flickr 没给的尺寸没有键。
  sizes: Partial<Record<FlickrSize, { url: string; width: number; height: number }>>;
  url: string;
  // 已经不在照片流里了（删了或设为不公开）。
  gone?: boolean;
}

export type FlickrSizes = FlickrPhoto['sizes'];

export interface FlickrAlbum {
  // Flickr 的相册号。
  id: string;
  title: string;
  description: string;
  photo_count: number;
  video_count: number;
  created_at: string;
  updated_at: string;
  // 主照片号和它的各尺寸（就是封面），主照片不公开就是 null。
  primary: string | null;
  cover: FlickrSizes | null;
  url: string;
  gone: boolean;
}

// 拍摄参数（ognb 的 flickr_details 从 flickr.photos.getExif 取的）：camera 是 Flickr 认出的相机名，
// tags 是 EXIF 字段名到 Flickr 给的原样文本（ExifTool 的写法）。所有者设成不公开的两样都空。
export interface FlickrExif {
  camera: string;
  tags: Record<string, string>;
}

// 地点（flickr.photos.geo.getLocation）：经纬度、精度和各级地点名（Flickr 给的英文名，没有的级别没有键）。
export interface FlickrLocation {
  latitude: number;
  longitude: number;
  accuracy: number;
  neighbourhood?: string;
  locality?: string;
  county?: string;
  region?: string;
  country?: string;
}

// 照片页用的：一张照片，加上包含它的相册、拍摄参数和地点（还没取到、没有的是 null；照片参数怎么显示见 lib/exif.ts）。
export interface FlickrPhotoPage extends FlickrPhoto {
  albums: FlickrAlbum[];
  // 旧评论（只有 Piwigo 的照片有），按时间从早到晚；内容是纯文本。
  comments?: { date: string; author: string; content: string }[];
  // 授权协议的代号（lib/media.ts 的 LICENSES），只有 Piwigo 的照片有。
  license?: string | null;
  exif?: FlickrExif | null;
  location?: FlickrLocation | null;
}

// 相册页用的：一本相册，加上它的照片（按相册里的顺序）。total 是相册里照片的个数，成员还没取到是 null。
// 合集的摘要（be/app/api.py 的 _collection_items）：下面所有层的相册有几本、下一级有几个合集，封面是排在最前面那本相册的。
export interface FlickrCollection {
  id: string;
  title: string;
  updated_at: string;
  album_count: number;
  collection_count: number;
  primary: string | null;
  cover: FlickrSizes | null;
}

export interface FlickrCollectionPage extends FlickrCollection {
  description: string;
  // 上面各级，从近到远。
  parents: FlickrCollection[];
  collections: FlickrCollection[];
  albums: FlickrAlbum[];
}

// 合集分两种，一个合集只装一种（所有者要分开写明）：直接装相册的是「相册合集」，装着下级合集的是「上级合集」。
export function collectionKind(c: FlickrCollection): 'albumCollection' | 'upperCollection' {
  return c.collection_count > 0 ? 'upperCollection' : 'albumCollection';
}

// 合集卡片和合集页上那一行：上级合集只写几个相册合集（所有者定的，不写相册总数），相册合集写几本相册。
export function collectionCount(c: FlickrCollection, t: (key: string, vars?: Record<string, string | number>) => string): string {
  return c.collection_count > 0
    ? t('collection.subcollections', { n: c.collection_count })
    : t('collection.albums', { n: c.album_count });
}

export function piwigoCollection(runtime: Runtime, origin: string, id: string): Promise<Fetched<FlickrCollectionPage>> {
  return cachedOne<FlickrCollectionPage>(runtime, origin, `/v1/piwigo/collections/${id}`, `piwigo-collection/${id}`);
}

export interface FlickrAlbumPage extends FlickrAlbum {
  // 直接装着这本相册的合集；只有 Piwigo 的相册有。
  collections?: FlickrCollection[];
  photos: FlickrPhoto[];
  total: number | null;
  next_offset: number | null;
}

// ognb 一次最多给多少张（be/app/api.py 的 MAX_LIMIT）。
const ALBUM_CHUNK = 500;

// 照片页、相册页取的一条：ognb 说没有是 'missing'（页面回 404），ognb 够不着又没有旧的是 'unavailable'（页面回 503）。
export type Fetched<T> = T | 'missing' | 'unavailable';

// 照片、相册、照片流 Flickr 和 Piwigo 共用一套类型和函数：ognb 给的结构一样（be/app/piwigo.py），按号的格式认是哪一边的。
export type PhotoSource = 'flickr' | 'piwigo';

export function photoSource(id: string): PhotoSource {
  return mediaSource(id) === 'piwigo' ? 'piwigo' : 'flickr';
}

export function flickrPhoto(runtime: Runtime, origin: string, id: string): Promise<Fetched<FlickrPhotoPage>> {
  const s = photoSource(id);
  return cachedOne<FlickrPhotoPage>(runtime, origin, `/v1/${s}/photos/${id}`, `${s}-photo/${id}`);
}

// 相册页不分页（所有者定的），一次取全部照片：ognb 一次最多给 ALBUM_CHUNK 张，多的接着往后取，每一段各自放边缘缓存；
// 哪一段 ognb 说没有或者够不着，整本就按那样算。
export async function flickrAlbum(runtime: Runtime, origin: string, id: string): Promise<Fetched<FlickrAlbumPage>> {
  let album: FlickrAlbumPage | null = null;
  let offset = 0;
  for (;;) {
    const part = await cachedOne<FlickrAlbumPage>(runtime, origin, `/v1/${photoSource(id)}/albums/${id}?limit=${ALBUM_CHUNK}&offset=${offset}`,
      `${photoSource(id)}-album/${id}?offset=${offset}`);
    if (typeof part === 'string') return part;
    if (album) album.photos.push(...part.photos);
    else album = part;
    if (part.next_offset === null || part.next_offset <= offset) break;
    offset = part.next_offset;
  }
  album.next_offset = null;
  return album;
}

// 照片页点大图打开的浮层看的：照片流里一张照片和它前后各 STREAM_AROUND 张（所有者要的 50 张），按 Flickr 的发布时间从早到晚；
// start 是 items 第一张在整个照片流里排第几（最早的是 1），total 是照片流一共几张。
export const STREAM_AROUND = 50;

export interface FlickrStream {
  items: FlickrPhoto[];
  start: number;
  total: number;
}

export function flickrStream(runtime: Runtime, origin: string, id: string): Promise<Fetched<FlickrStream>> {
  const s = photoSource(id);
  return cachedOne<FlickrStream>(runtime, origin, `/v1/${s}/photos/${id}/stream?n=${STREAM_AROUND}`, `${s}-stream/${id}?n=${STREAM_AROUND}`);
}

// 影像：所有者公开的照片（Piwigo；那边还没有时用 Flickr 的照片和视频）。取一个 60 条的随机样本放边缘缓存，每次打开在样本里再抽几条。
export async function flickrPhotos(runtime: Runtime, origin: string): Promise<FlickrPhoto[]> {
  const own = await cachedItems<FlickrPhoto>(runtime, origin, '/v1/piwigo/random?n=60', 'piwigo-random?n=60');
  return own.length > 0 ? own : cachedItems<FlickrPhoto>(runtime, origin, '/v1/flickr/random?n=60', 'flickr-random?n=60');
}

// 所有者的全部相册（不含删了、不公开的），相册页「随机相册」从里面挑。
export async function flickrAlbums(runtime: Runtime, origin: string): Promise<FlickrAlbum[]> {
  const own = await cachedItems<FlickrAlbum>(runtime, origin, '/v1/piwigo/albums', 'piwigo-albums');
  return own.length > 0 ? own : cachedItems<FlickrAlbum>(runtime, origin, '/v1/flickr/albums', 'flickr-albums');
}

// Instagram：所有者账号发的帖子（图片、视频、轮播），属于「影像」栏。ognb 把图下载存着（Instagram 的图地址会过期），
// 页面经本站的图片代理 /img/instagram/{图号}（pages/img/instagram/[id].ts → instagramImage）取。视频只有封面，点了去 Instagram 看。
// 大陆访客整个看不到 Instagram（所有者 2026-11-24 定的）：页面、图片、首页的格子都按 cf.country 过滤，见各处的 isMainlandChina。
export interface InstagramImage {
  // 媒体号（图片代理地址里的那个），不是帖子的 shortcode。
  id: string;
  media: 'photo' | 'video';
  // ognb 下载下来了没有；没有的没有图。
  available: boolean;
  width: number | null;
  height: number | null;
}

export interface InstagramPost {
  id: string;
  // 帖子地址 /p/{shortcode}/ 里那段，本站的页面是 /photo/{shortcode}。
  shortcode: string;
  // 轮播帖（一次发了好几张）是 carousel。
  media: 'photo' | 'video' | 'carousel';
  caption: string;
  url: string;
  posted_at: string;
  // 帖子自己的封面（视频是缩略图）；images 是要翻着看的每一张：轮播里的每一张，其余只有封面一张。
  cover: InstagramImage;
  images: InstagramImage[];
  gone: boolean;
}

export function instagramPost(runtime: Runtime, origin: string, shortcode: string): Promise<Fetched<InstagramPost>> {
  return cachedOne<InstagramPost>(runtime, origin, `/v1/instagram/posts/${shortcode}`, `instagram-post/${shortcode}`);
}

// 影像栏首页那一格用的：随机样本，封面都下载下来了；跟 Flickr 一样放边缘缓存。
export function instagramPosts(runtime: Runtime, origin: string): Promise<InstagramPost[]> {
  return cachedItems<InstagramPost>(runtime, origin, '/v1/instagram/random?n=60', 'instagram-random?n=60');
}

// 页面上一张图的本站地址和尺寸；没下载下来的没有。接口没给尺寸（认不出的格式）就按方图算，图加载出来以后不影响显示。
export function instagramImageSrc(img: InstagramImage): string | null {
  return img.available ? `/img/instagram/${img.id}` : null;
}

export function instagramBig(img: InstagramImage): FlickrBigImage | null {
  const src = instagramImageSrc(img);
  return src ? { src, srcset: '', width: img.width ?? 1080, height: img.height ?? 1080 } : null;
}

// 卡片、页头上标的类别：单图、组图、视频。
export function instagramKind(post: Pick<InstagramPost, 'media'>): MediaKind {
  return post.media === 'carousel' ? 'carousel' : post.media === 'video' ? 'video' : 'single';
}

// 帖子的标题：说明文字的第一行，太长截断；没有说明就按类型写。完整的说明放在页面正文里。
const INSTAGRAM_TITLE_MAX = 60;
export function instagramTitle(post: Pick<InstagramPost, 'caption' | 'media'>, fallback?: string): string {
  const first = post.caption.split('\n').map((l) => l.trim()).find(Boolean) ?? '';
  if (!first) return fallback ?? MEDIA_KIND_LABEL[instagramKind(post)];
  const chars = [...first];
  return chars.length > INSTAGRAM_TITLE_MAX ? `${chars.slice(0, INSTAGRAM_TITLE_MAX).join('')}…` : first;
}

const IG_IMAGE_ID = /^\d{5,30}$/;
const IG_IMAGE_KEEP_SECONDS = 30 * 24 * 3600;

// 图片代理：边缘缓存里有就直接给，没有就找 ognb 要、放进缓存（ccs 的 keepForever）。只认纯数字的图号，ognb 只给现有帖子的图：
// 帖子删了回 404（缓存里已有的最多再留 30 天）。ognb 说没有回 404，够不着回 502。
export async function instagramImage(runtime: Runtime, requestUrl: string, id: string): Promise<Response> {
  if (!IG_IMAGE_ID.test(id)) return new Response(null, { status: 404 });
  const u = new URL(requestUrl);
  u.search = '';
  const res = await keepForever({
    cache: runtime?.caches?.default,
    key: u.toString(),
    maxAge: IG_IMAGE_KEEP_SECONDS,
    waitUntil: waitUntilOf(runtime),
    load: async () => {
      const r = await ognbFetch(runtime, `/v1/instagram/images/${id}`);
      if (!r?.ok) return r;
      const type = r.headers.get('Content-Type') ?? '';
      // 只带图片本身和它的类型出去。
      return type.startsWith('image/') ? new Response(await r.arrayBuffer(), { headers: { 'Content-Type': type } }) : null;
    },
  });
  return res?.ok ? res : new Response(null, { status: res?.status === 404 ? 404 : 502 });
}

// Wikimedia Commons：所有者上传的图片和视频，现在还有 Wikipedia 页面在用的（所有者 2026-12-06 要的，属于「影像」栏，仅供海外：大陆访客首页不取不抽、
// 图片回 404，见各处的 isMainlandChina）。ognb 把缩略图下载存着，页面经本站的图片代理 /img/commons/{文件号}（pages/img/commons/[id].ts → commonsImage）取。
// 点卡片经跳转页去用到它的 Wikipedia 页面（ognb 给的 pages 里排第一的，英文、中文、日文版优先）。视频也只有一张静态图，叠播放键。
export interface CommonsPage {
  // 域名，如 zh.wikipedia.org。
  wiki: string;
  title: string;
  url: string;
}

const COMMONS_IMAGE_ID = /^\d{1,15}$/;
const COMMONS_IMAGE_KEEP_SECONDS = 30 * 24 * 3600;

// 图片代理：边缘缓存里有就直接给，没有就找 ognb 要、放进缓存。只认纯数字的文件号，ognb 只给现在还有页面在用的；没有回 404，够不着回 502。
export async function commonsImage(runtime: Runtime, requestUrl: string, id: string): Promise<Response> {
  if (!COMMONS_IMAGE_ID.test(id)) return new Response(null, { status: 404 });
  const u = new URL(requestUrl);
  u.search = '';
  const res = await keepForever({
    cache: runtime?.caches?.default,
    key: u.toString(),
    maxAge: COMMONS_IMAGE_KEEP_SECONDS,
    waitUntil: waitUntilOf(runtime),
    load: async () => {
      const r = await ognbFetch(runtime, `/v1/commons/images/${id}`);
      if (!r?.ok) return r;
      const type = r.headers.get('Content-Type') ?? '';
      return type.startsWith('image/') ? new Response(await r.arrayBuffer(), { headers: { 'Content-Type': type } }) : null;
    },
  });
  return res?.ok ? res : new Response(null, { status: res?.status === 404 ? 404 : 502 });
}

// GitHub：站长组织（ognb 的 github.org）的公开仓库，后台「内容」的「兴趣」Tab 全部列出（lib/admin.ts），勾选了的才在首页「兴趣」栏列出
// （所有者 2026-11-26 定的，勾选存在各站点的库里）。首页那一栏用的是后端现场选取的结果（lib/one.ts），不是这个。
export interface GithubRepo {
  // GitHub 的仓库号（改了名不变），勾选按它存。
  id: number;
  name: string;
  description: string;
  // GitHub 认的主要语言，认不出是空串。
  language: string;
  homepage: string;
  topics: string[];
  stars: number;
  // 别人的仓库复刻来的、空仓库（一次都没推送过）：后台标出来，勾不勾由所有者定。
  fork: boolean;
  empty: boolean;
  archived: boolean;
  created_at: string | null;
  // 最近一次推送的时间（ISO）。
  pushed_at: string | null;
  url: string;
  // 所有分支里最新的三笔提交（新的在前）；还没取到是空数组。message 是说明的第一行，branch 是这一笔所在的分支（同一笔在好几个分支上的标默认分支）。
  commits: { sha: string; message: string; date: string | null; branch: string }[];
}

// 对话框（components/Chat.astro）这时候能不能用：ognb 说机器人填了令牌、绑定了所有者、还在收消息。按后台改的小数据算，1 分钟新鲜：
// 所有者刚绑定好，最晚 1 分钟后菜单里就是「对话」；机器人停了也最晚 1 分钟后退回邮件。问不到就当不能用：消息要经 ognb 转，
// 它连不上时对话框发不出去，所以旧的回答只留 2 分钟，不像内容那样长期顶着用。
export async function chatReady(runtime: Runtime, origin: string): Promise<boolean> {
  const r = await cachedOne<{ ready: boolean }>(runtime, origin, '/v1/chat/ready', 'chat-ready', FRESH_ADMIN_MS, 120);
  return typeof r === 'object' && r.ready === true;
}

// 原文地址里的 __biz、mid、idx、sn 四个参数连成跳转页用的 id（lib/to.ts 的 WECHAT_ID）；认不出来返回 null。
export function wechatToId(url: string): string | null {
  let u: URL;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.hostname !== 'mp.weixin.qq.com') return null;
  const id = ['__biz', 'mid', 'idx', 'sn'].map((k) => u.searchParams.get(k) ?? '').join('~');
  return /^[A-Za-z0-9_=-]+~\d+~\d+~[0-9a-f]{32}$/.test(id) ? id : null;
}

// 视频（所有者定的）：B站和 YouTube 上同一个素材各一份，所有者在后台手工配对（ognb 的对照表，各站点自己的）；
// 看哪一份按访客在哪定——大陆看 B站、境外看 YouTube；只在 B站的大家都看 B站，只在 YouTube 的大陆访客看不到（pickVideo）。
export interface BiliVideo {
  bvid: string;
  aid: number;
  // 第一 P 的 cid，嵌入播放器要带；ognb 还没取到是 null。
  cid: number | null;
  title: string;
  description: string;
  // i0.hdslb.com 上的封面（B站图床认 Referer，页面上用 bilibiliCoverSrc 经本站代理取）。
  cover: string;
  // 秒。
  duration: number;
  published_at: string;
  view_count: number | null;
  url: string;
  gone?: boolean;
}

export interface YtVideo {
  id: string;
  title: string;
  description: string;
  thumbnail: string;
  thumbnail_width: number;
  thumbnail_height: number;
  duration: number;
  published_at: string;
  url: string;
  gone?: boolean;
}

// 一条视频作品：配了对的两份都有，只在一个平台上的另一份是 null。
export interface VideoWork {
  bilibili: BiliVideo | null;
  youtube: YtVideo | null;
}

// B站合集（id 是 ss<合集号>）和系列（sr<系列号>）。
export interface BiliCollection {
  id: string;
  kind: 'season' | 'series';
  name: string;
  description: string;
  cover: string;
  count: number;
  // 里面最新那个视频的发布时间，卡片上的日期用它；空的合集是 null。
  updated_at: string | null;
  url: string;
  gone?: boolean;
}

export interface VideoPage extends VideoWork {
  collections: BiliCollection[];
}

export interface BiliCollectionPage extends BiliCollection {
  videos: BiliVideo[];
}

// 视频页：id 是 B站或 YouTube 的视频号，配了对的两份都给。
export function videoWork(runtime: Runtime, origin: string, id: string): Promise<Fetched<VideoPage>> {
  return cachedOne<VideoPage>(runtime, origin, `/v1/videos/${id}`, `video/${id}`, FRESH_ADMIN_MS);
}

export function bilibiliCollection(runtime: Runtime, origin: string, id: string): Promise<Fetched<BiliCollectionPage>> {
  return cachedOne<BiliCollectionPage>(runtime, origin, `/v1/bilibili/collections/${id}`, `bilibili-collection/${id}`);
}

// 合集页上每个视频要知道有没有配 YouTube（境外访客看 YouTube 那一份）。
export async function videoPairs(runtime: Runtime, origin: string): Promise<Map<string, string>> {
  const r = await cachedOne<{ pairs: { bilibili: string; youtube: string }[] }>(runtime, origin, '/v1/videos/pairs', 'video-pairs', FRESH_ADMIN_MS);
  return new Map(typeof r === 'string' ? [] : r.pairs.map((p) => [p.bilibili, p.youtube]));
}

export type PickedVideo = { platform: 'bilibili'; video: BiliVideo } | { platform: 'youtube'; video: YtVideo };

// 这位访客看哪一份：大陆看 B站（只在 YouTube 的看不到，返回 null）；境外有 YouTube 就看 YouTube，没有就看 B站。
// 已经删了或不公开的那一份当作没有。
export function pickVideo(work: VideoWork, mainland: boolean): PickedVideo | null {
  const b = work.bilibili && !work.bilibili.gone ? work.bilibili : null;
  const y = work.youtube && !work.youtube.gone ? work.youtube : null;
  if (mainland) return b ? { platform: 'bilibili', video: b } : null;
  if (y) return { platform: 'youtube', video: y };
  return b ? { platform: 'bilibili', video: b } : null;
}

export function pickedId(p: PickedVideo): string {
  return p.platform === 'bilibili' ? p.video.bvid : p.video.id;
}

// B站封面：图床上的文件按 16:10 居中裁成要的宽度（B站自己的卡片也是这个比例，图床认 @{宽}w_{高}h_1c 这种后缀），
// 经本站 /img/bilibili/{宽}/{文件名} 取。比例固定，图没加载时卡片就是对的大小。
export const BILIBILI_COVER_WIDTHS = [320, 480, 640, 960, 1280] as const;
export const BILIBILI_COVER_RATIO = 16 / 10;
const BILI_FILE = /^[0-9a-f]{40}\.(?:jpe?g|png|gif|webp)$/i;
const BILI_HOST = /^https:\/\/i[0-9]\.hdslb\.com\/bfs\/archive\//;

function bilibiliCoverFile(cover: string): string | null {
  if (!BILI_HOST.test(cover)) return null;
  const file = cover.slice(cover.lastIndexOf('/') + 1);
  return BILI_FILE.test(file) ? file : null;
}

export function bilibiliCoverSrc(cover: string, width: (typeof BILIBILI_COVER_WIDTHS)[number]): string | null {
  const file = bilibiliCoverFile(cover);
  return file ? `/img/bilibili/${width}/${file}` : null;
}

// YouTube 缩略图：i.ytimg.com 上按视频号固定的几档，经本站 /img/youtube/{视频号}/{档} 取。mq 是 320×180、hq 480×360（上下有黑边）、
// sd 640×480（同样有黑边）、maxres 1280×720（不是每个视频都有）。页面上用 16:9 的 mq 和 maxres。
export const YOUTUBE_THUMBS = { mq: [320, 180], maxres: [1280, 720] } as const;
const YT_ID = /^[0-9A-Za-z_-]{11}$/;

export function youtubeThumbSrc(id: string, size: keyof typeof YOUTUBE_THUMBS): string | null {
  return YT_ID.test(id) ? `/img/youtube/${id}/${size}` : null;
}

// 图片代理（B站封面、YouTube 缩略图、知乎视频封面）：边缘缓存按本站地址存、一直留着（同一个地址的图不会变）；取不到回 502，图床说没有回 404。
async function proxyImage(runtime: Runtime, requestUrl: string, upstream: string, headers: Record<string, string> = {}): Promise<Response> {
  const u = new URL(requestUrl);
  u.search = '';
  const res = await keepForever({
    cache: runtime?.caches?.default,
    key: u.toString(),
    maxAge: COVER_KEEP_SECONDS,
    waitUntil: waitUntilOf(runtime),
    load: async () => {
      let r: Response;
      try {
        // 不带 Referer：B站图床从别的网站引用回 403，不带就给。
        r = await fetch(upstream, { headers, referrerPolicy: 'no-referrer', signal: AbortSignal.timeout(TIMEOUT_MS * 4) });
      } catch {
        return null;
      }
      const type = r.headers.get('Content-Type') ?? '';
      if (!r.ok) return r;
      return type.startsWith('image/') ? new Response(await r.arrayBuffer(), { headers: { 'Content-Type': type } }) : null;
    },
  });
  return res?.ok ? res : new Response(null, { status: res?.status === 404 ? 404 : 502 });
}

export function bilibiliImage(runtime: Runtime, requestUrl: string, width: string, file: string): Promise<Response> {
  const w = Number(width);
  if (!(BILIBILI_COVER_WIDTHS as readonly number[]).includes(w) || !BILI_FILE.test(file)) return Promise.resolve(new Response(null, { status: 404 }));
  const h = Math.round(w / BILIBILI_COVER_RATIO);
  return proxyImage(runtime, requestUrl, `https://i0.hdslb.com/bfs/archive/${file}@${w}w_${h}h_1c.webp`);
}

export function youtubeImage(runtime: Runtime, requestUrl: string, id: string, size: string): Promise<Response> {
  if (!YT_ID.test(id) || !(size in YOUTUBE_THUMBS)) return Promise.resolve(new Response(null, { status: 404 }));
  const file = size === 'mq' ? 'mqdefault.jpg' : 'maxresdefault.jpg';
  return proxyImage(runtime, requestUrl, `https://i.ytimg.com/vi/${id}/${file}`);
}

// 知乎视频的封面：知乎图床（pic1.zhimg.com、picx.zhimg.com 这些，同一个文件哪台都给）上的 v2 文件。知乎给的是原图（PNG，上兆），
// 卡片只要宽 720 的 WebP（图床认 {文件}_720w.webp 这种写法，二三十 KB，卡片高 13rem 时高密度屏也够清楚），经本站 /img/zhihu/{文件}_720w.webp 取。
// 认不出的地址不给图（卡片就不放这一条）。
const ZHIMG = /^https:\/\/pic[0-9a-z]*\.zhimg\.com\/(?:\d+\/)?(v2-[0-9a-f]{32})(?:_[0-9a-z]+)?\.(?:jpe?g|png|webp|gif)(?:[?#].*)?$/i;
const ZHIHU_COVER_FILE = /^v2-[0-9a-f]{32}_720w\.webp$/;

export function zhihuCoverSrc(cover: string): string | null {
  const m = ZHIMG.exec(cover);
  return m ? `/img/zhihu/${m[1].toLowerCase()}_720w.webp` : null;
}

export function zhihuImage(runtime: Runtime, requestUrl: string, file: string): Promise<Response> {
  if (!ZHIHU_COVER_FILE.test(file)) return Promise.resolve(new Response(null, { status: 404 }));
  return proxyImage(runtime, requestUrl, `https://pic1.zhimg.com/${file}`);
}

// 时长：秒换成 1:02:03 / 4:05 这样。
export function formatDuration(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  const ss = String(s).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

// 拍摄日期（相机本地时间的日期部分）；Flickr 没给拍摄时间就用上传时间的北京日期。
export function takenDate(photo: FlickrPhoto): string {
  // 自己的照片（Piwigo）给的是时刻，按访客时区显示；Flickr 的是相机钟点、不带时区，只取日期。
  const taken = photo.date_taken;
  return (isInstant(taken) ? taken : taken.slice(0, 10)) || photo.uploaded_at;
}

const FLICKR_HOST = 'https://live.staticflickr.com/';
// 图床上的路径：{服务器号}/{照片号}_{secret}[_{尺寸}].{jpg|png|gif}。
const FLICKR_PATH = /^\d+\/\d+_[0-9a-f]+(?:_[a-z0-9]+)?\.(?:jpg|png|gif)$/;

// 页面上用的图片地址是裸图 /image/{照片号}/{尺寸}（pages/image/[...rest].ts → flickrPhotoImage），不直接露出图床地址：
// 搜索引擎从页面的 <img> 收录到的就是这个干净、稳定的地址；Flickr 在大陆打不开，经本站代理大陆访客也看得到。
// 这张照片没有这一档（或地址不在 Flickr 图床上）返回 null。
export function flickrImageSrc(photo: FlickrPhoto, size: FlickrSize): string | null {
  return hasImage(photo.sizes[size]?.url) ? `/image/${photo.id}/${size}` : null;
}

// 大图：从 320 到默认档（lib/media.ts 的 FLICKR_DEFAULT_IMG_SIZE）的各档裸图 /image/{照片号}/{尺寸} 都列进 srcset
// （更小的是方形裁切或缩略图），宽度用这一档的实际像素宽，由浏览器按图的显示宽度和像素密度挑一档。src 是规范地址 /image/{照片号}
// （默认档），搜索引擎收录的、og:image 用的都是它。照片页的大图、相册页的封面和灯箱共用。一档能用的都没有返回 null。
export interface FlickrBigImage {
  src: string;
  srcset: string;
  // 默认档的像素尺寸，也是图最大显示多宽。
  width: number;
  height: number;
}

export function flickrBigImage(id: string, sizes: FlickrSizes): FlickrBigImage | null {
  const has = (s: FlickrImgSize) => hasImage(sizes[s]?.url);
  const top = defaultImgSize(has);
  if (!top) return null;
  const from = FLICKR_IMG_SIZES.findIndex((s) => s.key === 'n');
  const to = FLICKR_IMG_SIZES.findIndex((s) => s.key === top);
  // Piwigo 里有的尺寸简写是同一档图：同一个宽度只列一次。
  const widths = new Map<number, string>();
  for (const s of FLICKR_IMG_SIZES.slice(from, to + 1).filter((s) => has(s.key))) widths.set(sizes[s.key]!.width, s.key);
  const srcset = [...widths].map(([w, key]) => `/image/${id}/${key} ${w}w`).join(', ');
  const { width, height } = sizes[top]!;
  return { src: `/image/${id}`, srcset, width, height };
}

// 大图的显示宽度：尽量宽（窗口两边各留 1.25rem，跟正文栏一样），整张放得进给它的高度，也不放大到超过默认档的像素宽。
// 样式（styles/media.css 的 .photo-big、相册页的灯箱）按 bigImageStyle 给的 --r（宽高比）、--w（默认档的像素宽）算这个宽度，
// bigImageSizes 把同一个宽度写进 sizes 给浏览器挑 srcset。height 是给图的高度：照片页、相册封面是一屏的 90%，灯箱再减掉日期行和标题。
export function bigImageStyle(big: FlickrBigImage): string {
  return `--r: ${(big.width / big.height).toFixed(4)}; --w: ${big.width}px`;
}

export function bigImageSizes(big: FlickrBigImage, height: string): string {
  return `min(calc(100vw - 2.5rem), calc((${height}) * ${(big.width / big.height).toFixed(4)}), ${big.width}px)`;
}

// 相册封面就是它的主照片：/image/{主照片号}/{尺寸}。
export function flickrCoverSrc(album: FlickrAlbum, size: FlickrSize): string | null {
  return album.primary && hasImage(album.cover?.[size]?.url) ? `/image/${album.primary}/${size}` : null;
}

// 这一档有没有图：Flickr 图床上的文件，或 Piwigo 的（ognb 给的是 piwigo:{档名}）。
function hasImage(url: string | undefined): boolean {
  return !!url && (url.startsWith('piwigo:') || flickrPath(url) !== null);
}

// Piwigo 的裸图：各尺寸简写在 ognb 里对着最接近的一档缩略图，经 ognb 现取、在边缘缓存。不写尺寸给默认档，要原图、3K 以上的给最大一档。
// 地址里不带版本：缓存下来 FRESH_MS 之内直接给，过了带着 ETag 问一次（撤下的、换过的这时生效），ognb 够不着给旧的。
// 一张图只问这一次、不先取照片详情，公开不公开由 ognb 在取图时核对：相册页一次几百张小图。
const FETCHED_AT = 'X-Fetched-At';
// 几百张同时要的时候排在后面的得多等。
const IMAGE_TIMEOUT_MS = 15 * 1000;

async function piwigoPhotoImage(runtime: Runtime, request: Request, id: string, size: ImageSizeParam | null): Promise<Response> {
  const origin = new URL(request.url).origin;
  const pick = size === 'max' ? FLICKR_IMG_SIZES[FLICKR_IMG_SIZES.length - 1].key : size ?? FLICKR_DEFAULT_IMG_SIZE;
  const cache = runtime?.caches?.default;
  const key = new Request(`${origin}/img/piwigo/${pick}/${id}`);
  let image = cache ? await cache.match(key) : undefined;
  if (!image || Date.now() - Number(image.headers.get(FETCHED_AT)) >= FRESH_MS) {
    const have = image?.headers.get('ETag');
    const r = await ognbFetch(runtime, `/v1/piwigo/images/${id}?size=${pick}`, undefined, IMAGE_TIMEOUT_MS, have ? { 'If-None-Match': have } : {});
    if (r?.status === 404) return new Response(null, { status: 404 });
    const from = r?.status === 304 ? image : r?.ok && r.headers.get('Content-Type')?.startsWith('image/') ? r : undefined;
    if (from) {
      const body = await from.arrayBuffer();
      const kept = {
        'Content-Type': from.headers.get('Content-Type')!,
        ETag: from.headers.get('ETag') ?? '',
        'Cache-Control': `max-age=${COVER_KEEP_SECONDS}`,
        [FETCHED_AT]: String(Date.now()),
      };
      image = new Response(body, { headers: kept });
      if (cache) {
        const put = cache.put(key, new Response(body, { headers: kept }));
        const waitUntil = waitUntilOf(runtime);
        if (waitUntil) waitUntil(put);
        else await put;
      }
    }
  }
  if (!image) return new Response(null, { status: 502 });
  const headers = new Headers({ 'Cache-Control': 'public, max-age=86400' });
  const etag = image.headers.get('ETag');
  if (etag) headers.set('ETag', etag);
  if (size === FLICKR_DEFAULT_IMG_SIZE) headers.set('Link', `<${origin}/image/${id}>; rel="canonical"`);
  if (etag && request.headers.get('If-None-Match') === etag) return new Response(null, { status: 304, headers });
  headers.set('Content-Type', image.headers.get('Content-Type') ?? 'image/jpeg');
  return new Response(image.body, { status: 200, headers });
}

// 自己的视频 /clip/{照片号}.mp4（pages/clip/[file].ts）：只给公开的视频；播放器要的那一段（Range）原样转给 ognb，边收边给。
export async function piwigoClip(runtime: Runtime, request: Request, id: string): Promise<Response> {
  const photo = await flickrPhoto(runtime, new URL(request.url).origin, id);
  if (photo === 'unavailable') return new Response(null, { status: 503 });
  if (photo === 'missing' || photo.gone || photo.media !== 'video') return new Response(null, { status: 404 });
  const range = request.headers.get('Range');
  const r = await ognbFetch(runtime, `/v1/piwigo/videos/${id}`, undefined, VIDEO_TIMEOUT_MS, range ? { Range: range } : {});
  if (!r || (!r.ok && r.status !== 416)) return new Response(null, { status: r?.status === 404 ? 404 : 502 });
  const headers = new Headers({ 'Cache-Control': 'public, max-age=86400' });
  for (const name of ['Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges']) {
    const value = r.headers.get(name);
    if (value) headers.set(name, value);
  }
  return new Response(r.body, { status: r.status, headers });
}

// 超时管到整段传完为止，视频要给得长。
const VIDEO_TIMEOUT_MS = 10 * 60 * 1000;

function flickrPath(url: string | undefined): string | null {
  if (!url?.startsWith(FLICKR_HOST)) return null;
  const path = url.slice(FLICKR_HOST.length);
  return FLICKR_PATH.test(path) ? path : null;
}

// 从 Flickr 图床取一张图：边缘缓存里有就直接给，没有就去取、放进缓存（ccs 的 keepForever）。图床地址里带着照片的 secret，
// 照片换了地址就变，同一个地址的图不会变，可以一直缓存；缓存按图床路径存（键是本站 origin 下的 /img/flickr/{路径}，
// 只当缓存的键，没有这个路由）。只认图床那种路径。图床说没有回 404，够不着回 502。
// 图床回 429（嫌请求太多，Flickr 对 Cloudflare 机房的 IP 时不时不给大的几档）记 FLICKR_429_SECONDS，这期间同一张不再去问，
// 直接当取不到，免得每次多等一趟、也不接着催它。
const FLICKR_429_SECONDS = 600;

export async function flickrImage(runtime: Runtime, origin: string, path: string): Promise<Response> {
  if (!FLICKR_PATH.test(path)) return new Response(null, { status: 404 });
  const cache = runtime?.caches?.default;
  const tooMany = new Request(`${origin}/img/flickr-429/${path}`);
  if (await cache?.match(tooMany)) return new Response(null, { status: 502, headers: { 'X-Upstream': '429 (remembered)' } });
  let upstream = '';
  const res = await keepForever({
    cache: runtime?.caches?.default,
    key: `${origin}/img/flickr/${path}`,
    maxAge: COVER_KEEP_SECONDS,
    waitUntil: waitUntilOf(runtime),
    load: async () => {
      let r: Response;
      try {
        r = await fetch(FLICKR_HOST + path, { signal: AbortSignal.timeout(TIMEOUT_MS * 4) });
      } catch (e) {
        upstream = `fetch failed: ${(e as Error).message}`;
        return null;
      }
      const type = r.headers.get('Content-Type') ?? '';
      upstream = `${r.status} ${type}`;
      // 只带图片本身和它的类型出去；回的不是图片（比如验证页）当取不到处理。
      if (!r.ok) return r;
      return type.startsWith('image/') ? new Response(await r.arrayBuffer(), { headers: { 'Content-Type': type } }) : null;
    },
  });
  if (res?.status === 429 && cache) {
    const put = cache.put(tooMany, new Response('', { headers: { 'Cache-Control': `max-age=${FLICKR_429_SECONDS}` } }));
    const waitUntil = waitUntilOf(runtime);
    if (waitUntil) waitUntil(put);
    else await put;
  }
  // 取不到时在 X-Upstream 里写明 Flickr 回了什么，排查用。
  return res?.ok ? res : new Response(null, { status: res?.status === 404 ? 404 : 502, headers: { 'X-Upstream': upstream } });
}

// 裸图：/image/{id}、/image/{id}/{尺寸}（pages/image/[...rest].ts）——不是页面，就是图片本身。先按照片号查出这一档在图床上的地址
// （单张照片的取数，边缘缓存 10 分钟），再从图床取（flickrImage）。不在全量表里、已经不在照片流里、没有这一档的都回 404；
// size 是 null 就给照片的默认档（lib/media.ts 的 defaultImgSize，一般是 l）。
// 这一档图床给不了（不是「没有」，是取不到，比如 429）就往小一档一档退，给第一张取得到的：页面上的图总显示得出来，
// Flickr 放开了自动回到这一档。退下来的那张浏览器只缓存 FALLBACK_BROWSER_SECONDS，ETag 是实际给出的那张的文件名。
// 对搜索引擎友好（所有者要的）：ETag 是图床上的文件名（换了图就变），带 If-None-Match 再问、没变回 304；
// /image/{id} 是规范地址，写了尺寸而那一档正好是默认那档时，用 Link: rel="canonical" 指回去。
// 同一个 /image 地址背后的图会变（照片换了），所以浏览器那边只缓存一天。
const FALLBACK_BROWSER_SECONDS = 3600;

export async function flickrPhotoImage(runtime: Runtime, request: Request, id: string, size: ImageSizeParam | null): Promise<Response> {
  if (photoSource(id) === 'piwigo') return piwigoPhotoImage(runtime, request, id, size);
  const origin = new URL(request.url).origin;
  const photo = await flickrPhoto(runtime, origin, id);
  if (photo === 'unavailable') return new Response(null, { status: 503 });
  if (photo === 'missing' || photo.gone) return new Response(null, { status: 404 });
  const has = (s: FlickrImgSize) => !!flickrPath(photo.sizes[s]?.url);
  const defaultSize = defaultImgSize(has);
  const pick = size === 'max' ? [...FLICKR_IMG_SIZES].reverse().map((s) => s.key).find(has) : size ?? defaultSize;
  if (!pick || !has(pick)) return new Response(null, { status: 404 });
  const order = FLICKR_IMG_SIZES.slice(0, FLICKR_IMG_SIZES.findIndex((s) => s.key === pick) + 1).map((s) => s.key).filter(has).reverse();
  let res: Response = new Response(null, { status: 502 });
  for (const s of order) {
    const path = flickrPath(photo.sizes[s]?.url)!;
    const fallback = s !== pick;
    const headers = new Headers({
      ETag: `"${path.slice(path.lastIndexOf('/') + 1, path.lastIndexOf('.'))}"`,
      'Cache-Control': `public, max-age=${fallback ? FALLBACK_BROWSER_SECONDS : 86400}`,
    });
    if (size && size === defaultSize) headers.set('Link', `<${origin}/image/${id}>; rel="canonical"`);
    if (request.headers.get('If-None-Match') === headers.get('ETag')) return new Response(null, { status: 304, headers });
    res = await flickrImage(runtime, origin, path);
    if (res.ok) {
      headers.set('Content-Type', res.headers.get('Content-Type') ?? 'image/jpeg');
      return new Response(res.body, { status: 200, headers });
    }
    if (res.status === 404) return res;
  }
  return res;
}

export async function doubanPhoto(runtime: Runtime, requestUrl: string, id: string): Promise<Response> {
  if (!/^\d{1,20}$/.test(id)) return new Response(null, { status: 404 });
  const u = new URL(requestUrl);
  u.search = '';
  const chosen = (await doubanWorks(runtime, u.origin)).some((w) => w.showcase.photo?.id === id);
  if (!chosen) return new Response(null, { status: 404 });
  const res = await keepForever({
    cache: runtime?.caches?.default,
    key: u.toString(),
    maxAge: COVER_KEEP_SECONDS,
    waitUntil: waitUntilOf(runtime),
    load: async () => {
      const r = await ognbFetch(runtime, `/v1/douban/photos/${id}`);
      return r?.ok ? new Response(await r.arrayBuffer(), { headers: { 'Content-Type': 'image/jpeg' } }) : r;
    },
  });
  return res?.ok ? res : new Response(null, { status: res?.status === 404 ? 404 : 502 });
}

// 书封面的本站地址。豆瓣图床防盗链，浏览器直接拿不到，所以封面由 ognb 下载存着，
// 页面经本站的图片代理 /img/douban/{条目号}/{文件名}（pages/img/douban/[id]/[file].ts → doubanCover）取。
export function doubanCoverSrc(work: DoubanWork): string | null {
  return work.cover ? `/img/douban/${work.id}/${work.cover}` : null;
}

const COVER_ID = /^\d+$/;
const COVER_FILE = /^s\d+\.jpg$/;
// 地址里带着封面在图床上的文件名，豆瓣换了封面地址就变，同一个地址的图不会变，可以一直缓存。
const COVER_KEEP_SECONDS = 365 * 24 * 3600;

// 图片代理：边缘缓存里有就直接给，没有就找 ognb 要、放进缓存（ccs 的 keepForever）。只认条目号加图床文件名这种路径，
// 不替别的地址转发。ognb 说没有回 404，ognb 够不着回 502。
export async function doubanCover(runtime: Runtime, requestUrl: string, id: string, file: string): Promise<Response> {
  if (!COVER_ID.test(id) || !COVER_FILE.test(file)) return new Response(null, { status: 404 });
  const u = new URL(requestUrl);
  u.search = '';
  const res = await keepForever({
    cache: runtime?.caches?.default,
    key: u.toString(),
    maxAge: COVER_KEEP_SECONDS,
    waitUntil: waitUntilOf(runtime),
    load: async () => {
      const r = await ognbFetch(runtime, `/v1/douban/covers/${id}/${file}`);
      // 只带图片本身和它的类型出去，ognb 那边的其它响应头不往外传。
      return r?.ok ? new Response(await r.arrayBuffer(), { headers: { 'Content-Type': 'image/jpeg' } }) : r;
    },
  });
  return res?.ok ? res : new Response(null, { status: res?.status === 404 ? 404 : 502 });
}

function waitUntilOf(runtime: Runtime): ((p: Promise<unknown>) => void) | undefined {
  return runtime?.ctx ? (p) => runtime.ctx.waitUntil(p) : undefined;
}

// 带令牌请求 ognb 的一个接口。没配令牌、超时、网络错误都返回 null，由调用的地方兜底。
// 公开的读接口用 OGNB_API_TOKEN；/v1/admin/ 下的（后台的设置和访问统计，读写都算）用另一个令牌 OGNB_ADMIN_TOKEN，
// ognb 那边只认它。write 是写请求的方法和 JSON 请求体。
export async function ognbFetch(
  runtime: Runtime,
  apiPath: string,
  write?: { method: 'PUT' | 'POST'; body: unknown },
  timeoutMs = TIMEOUT_MS,
  extra: Record<string, string> = {},
): Promise<Response | null> {
  const env = runtime?.env as Record<string, string | undefined> | undefined;
  const token = apiPath.startsWith('/v1/admin/') ? env?.OGNB_ADMIN_TOKEN : env?.OGNB_API_TOKEN;
  if (!token) return null;
  // 取不到时记一行，Cloudflare 的实时日志里看得到原因；只记路径（查询串里有对话暗号），404 是正常的「没有」。
  const what = `ognb ${write?.method ?? 'GET'} ${apiPath.split('?')[0]}`;
  try {
    const res = await fetch(`${env?.OGNB_API_BASE || DEFAULT_BASE}${apiPath}`, {
      method: write?.method ?? 'GET',
      headers: { Authorization: `Bearer ${token}`, ...(write ? { 'Content-Type': 'application/json' } : {}), ...extra },
      body: write ? JSON.stringify(write.body) : undefined,
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!res.ok && res.status !== 404 && res.status !== 304) console.error(`${what} -> ${res.status}`);
    return res;
  } catch (e) {
    console.error(`${what} 没连上：${e instanceof Error ? e.message : e}`);
    return null;
  }
}

// 从 ognb 取一组条目，按文件开头说的规则放边缘缓存（ccs 的 staleOnError）：新鲜就直接用，过期去换，换不到用旧的，
// 都没有返回空数组。cacheName 只用来拼缓存的键（挂在本站 origin 下，不会被访问到），不带令牌。
async function cachedItems<T>(runtime: Runtime, origin: string, apiPath: string, cacheName: string, freshMs = FRESH_MS): Promise<T[]> {
  const text = await staleOnError({
    cache: runtime?.caches?.default,
    key: `${origin}/__ognb-cache/${cacheName}`,
    freshMs,
    keepSeconds: KEEP_SECONDS,
    contentType: 'application/json',
    waitUntil: waitUntilOf(runtime),
    load: async () => {
      const res = await ognbFetch(runtime, apiPath);
      if (!res?.ok) return null;
      const body = await res.text();
      // 不是 JSON 就当没取到（会抛），不拿坏的换掉旧池子。
      JSON.parse(body);
      return body;
    },
  });
  return text ? (JSON.parse(text) as { items: T[] }).items : [];
}

// 中枢发布的词表（pages/ns.ts）：正本在 ognb（be/app/one.py），几乎不变，照常 10 分钟新鲜期。
export function oneContext(runtime: Runtime, origin: string): Promise<Fetched<Record<string, unknown>>> {
  return cachedOne<Record<string, unknown>>(runtime, origin, '/v1/one/context', 'one-context');
}

// 从 ognb 取一个对象（单张照片、单本相册），跟 cachedItems 一样放边缘缓存。ognb 说没有（404）也缓存下来（存成 JSON 的 null），
// 免得每次打开一个不存在的地址都去问 ognb。
async function cachedOne<T>(runtime: Runtime, origin: string, apiPath: string, cacheName: string, freshMs = FRESH_MS, keepSeconds = KEEP_SECONDS): Promise<Fetched<T>> {
  const text = await staleOnError({
    cache: runtime?.caches?.default,
    key: `${origin}/__ognb-cache/${cacheName}`,
    freshMs,
    keepSeconds,
    contentType: 'application/json',
    waitUntil: waitUntilOf(runtime),
    load: async () => {
      const res = await ognbFetch(runtime, apiPath);
      if (res?.status === 404) return 'null';
      if (!res?.ok) return null;
      const body = await res.text();
      JSON.parse(body);
      return body;
    },
  });
  if (text === null) return 'unavailable';
  return (JSON.parse(text) as T | null) ?? 'missing';
}

export const ZHIHU_TYPE_LABEL: Record<ZhihuType, string> = {
  answer: '回答',
  article: '文章',
  pin: '想法',
  zvideo: '视频',
  question: '提问',
};

// 知乎的发布时间按北京时间的日期显示；中国没有夏令时，固定加 8 小时就够。
// 带时区的时刻（页面上按浏览器时区显示），区别于只有日期的文字（原样显示）。
export function isInstant(text: string): boolean {
  return /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:?\d\d)$/.test(text);
}

export function beijingDate(iso: string): string {
  return new Date(Date.parse(iso) + 8 * 3600 * 1000).toISOString().slice(0, 10);
}

const ENTITIES: Record<string, string> = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', mdash: '—', ndash: '–', hellip: '…',
  ldquo: '“', rdquo: '”', lsquo: '‘', rsquo: '’', middot: '·',
};

// 把 m.weibo.cn 的 HTML 洗成纯文本（老爬虫没有清洗过，存的都是原始 HTML）：
// - 链接卡片和地点签到（带 data-url，或里面有 url-icon / surl-text，文字是「网页链接」「上海·…」）整段去掉；
// - 话题、@某人只去掉标签、留下文字（早年的 @ 链接里带个认证小徽章图，跟着标签一起去掉）；
// - 表情图（alt 形如 [吃惊]，早年的 alt 没加引号）换成对应的 emoji，对不上的去掉，不显示成 [xx] 文字（所有者要求）；
// - 长微博末尾「…全文」那个链接去掉，只留省略号（全文不在数据里）；
// - KV 里有些长微博在 1024 个字符处被截断，末尾半截的标签、没闭合的链接卡片去掉；
// - 换行当空格，常见的 &mdash; 之类还原成字符。
const CARD = /\bdata-url=|url-icon|surl-text/i;

// 数据里出现过的全部 13 种微博表情（15 条微博、22 次）。
const WEIBO_EMOJI: Record<string, string> = {
  '[吃惊]': '😲', '[心]': '❤️', '[嘻嘻]': '😁', '[偷笑]': '🤭', '[给力]': '💪', '[鼓掌]': '👏', '[衰]': '😩',
  '[礼物]': '🎁', '[失望]': '😞', '[感冒]': '😷', '[馋嘴]': '🤤', '[舔屏]': '😋', '[兔子]': '🐰',
};

export function cleanWeibo(html: string): string {
  const text = html
    .replace(/<a\b([^>]*)>((?:(?!<\/a>)[\s\S])*)<\/a>/gi, (_m, attrs: string, inner: string) =>
      (CARD.test(attrs + inner) || inner.trim() === '全文' ? ' ' : inner))
    .replace(/<a\b[^>]*>(?![\s\S]*<\/a>)[\s\S]*$/i, '')
    .replace(/<[^>]*$/, '')
    .replace(/<img\b[^>]*?\balt=(?:"([^"]*)"|'([^']*)'|([^\s>]+))[^>]*>/gi,
      (_m, a?: string, b?: string, c?: string) => WEIBO_EMOJI[a ?? b ?? c ?? ''] ?? '')
    .replace(/<br\s*\/?>/gi, ' ')
    .replace(/<[^>]+>/g, '');
  return decodeEntities(text).replace(/\s+/g, ' ').trim();
}

function decodeEntities(s: string): string {
  return s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e: string) => {
    if (e[0] === '#') return String.fromCodePoint(e[1] === 'x' || e[1] === 'X' ? parseInt(e.slice(2), 16) : Number(e.slice(1)));
    return ENTITIES[e.toLowerCase()] ?? m;
  });
}

// Flickr 的标题、描述可以带 HTML（链接、加粗）：洗成纯文本，换行和段落留着（页面上按 pre-line 显示）。
export function flickrText(html: string): string {
  const text = html
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<\/p>/gi, '\n\n')
    .replace(/<[^>]+>/g, '');
  return decodeEntities(text).replace(/[ \t]+/g, ' ').replace(/ *\n */g, '\n').replace(/\n{3,}/g, '\n\n').trim();
}

// 列表接口给的摘要里，图片、视频、公式都被换成了 [图片] 这样的占位词，放在卡片上只是噪音。
export function cleanSummary(summary: string): string {
  return summary.replace(/\[(图片|视频|公式)\]/g, ' ').replace(/\s+/g, ' ').trim();
}

// ---- 所有者自己的两个编辑后台：WordPress（博客）和 MediaWiki（维基） ----
// 两个后台前面有门禁、公众进不去，内容经 ognb 给本站渲染：文章页 /{站点}/{文章号}、条目页 /wiki/{标题}（pages/[site]/、pages/wiki/）。
// 文章只给后台勾选了的（按令牌认站点，正式站、预览站各勾各的）；维基暂时整个不显示（ognb 的 mediawiki.on_site），条目一律没有。
// 正文里的图经本站 /img/wp/…、/img/mw/… 取（ognb 到内网现取）。正文 ognb 整理过：链接、图换成了本站的地址，本站没有的去掉了（be/app/inhouse_html.py）。

export interface WordpressPost {
  // 站点在多站点里的路径（asahi、journal……），本站文章页的地址用它。
  site: string;
  site_name: string;
  id: number;
  title: string;
  excerpt: string;
  published_at: string;
  modified_at: string;
  categories: string[];
}

export interface WordpressPostPage extends WordpressPost {
  html: string;
  tags: string[];
  // 特色图片（WordPress 里设了才有）：path 是上传目录下的路径，经 /img/wp/ 取；做页头的背景图。
  cover: { path: string; width: number; height: number } | null;
}

export interface WordpressSite {
  site: string;
  name: string;
  description: string;
}

export interface WikiEntry {
  id: number;
  title: string;
  display_title: string;
  excerpt: string;
  // 创建时间（第一版的时间）；ognb 还没补上的是 null，用最后编辑的时间。
  created_at: string | null;
  edited_at: string;
  categories: string[];
}

export type WikiPage = (Omit<WikiEntry, 'excerpt'> & { html: string; redirect_to?: undefined }) | { title: string; redirect_to: string };

export function wordpressSites(runtime: Runtime, origin: string): Promise<WordpressSite[]> {
  return cachedItems<WordpressSite>(runtime, origin, '/v1/wordpress/sites', 'wordpress-sites', FRESH_ADMIN_MS);
}

export function wordpressSitePosts(runtime: Runtime, origin: string, site: string): Promise<WordpressPost[]> {
  return cachedItems<WordpressPost>(runtime, origin, `/v1/wordpress/posts?site=${encodeURIComponent(site)}`, `wordpress-site/${site}`, FRESH_ADMIN_MS);
}

export function wordpressPost(runtime: Runtime, origin: string, site: string, id: string): Promise<Fetched<WordpressPostPage>> {
  return cachedOne<WordpressPostPage>(runtime, origin, `/v1/wordpress/posts/${encodeURIComponent(site)}/${id}`, `wordpress-post/${site}/${id}`, FRESH_ADMIN_MS);
}

export function wikiPage(runtime: Runtime, origin: string, title: string): Promise<Fetched<WikiPage>> {
  return cachedOne<WikiPage>(runtime, origin, `/v1/mediawiki/pages/${encodeURIComponent(title)}`, `wiki-page/${encodeURIComponent(title)}`);
}

// 条目页的地址：/wiki/ 后面是标题，空格写成下划线。路径里本来就合法的字符（/ : @ $ & + , ; =）不转义，跟 ognb 的 wiki_path 一样（正文里的链接是它拼的）：
// Astro 匹配路由前先 decodeURI，解码后还剩 %2B 这种它不解的编码、而别的字符又解码过，就当成多重编码回 404（C++示例 就是这样）。
export function wikiPath(title: string): string {
  return '/wiki/' + encodeURIComponent(title.replace(/ /g, '_')).replace(/%(?:2F|3A|40|24|26|2B|2C|3B|3D)/g, (m) => decodeURIComponent(m));
}

// 正文里的图：/img/wp/{上传目录下的路径}、/img/mw/{维基 images 目录下的路径}，只认这两种目录的样子，经 ognb 取（ognb 再按表核一遍）。
// 同一个地址的图会变（维基可以传新版覆盖同名文件），边缘缓存只留一天。
const INHOUSE_PATH = {
  wp: /^(?:sites\/\d+\/)?\d{4}\/\d{2}\/[^/]+$/,
  mw: /^(?:thumb\/)?[0-9a-f]\/[0-9a-f]{2}\/[^/]+(?:\/[^/]+)?$/,
} as const;
const INHOUSE_API = { wp: '/v1/wordpress/uploads/', mw: '/v1/mediawiki/images/' } as const;
const INHOUSE_KEEP_SECONDS = 24 * 3600;

export async function inhouseImage(runtime: Runtime, requestUrl: string, kind: keyof typeof INHOUSE_PATH): Promise<Response> {
  const u = new URL(requestUrl);
  u.search = '';
  const prefix = `/img/${kind}/`;
  const encoded = u.pathname.startsWith(prefix) ? u.pathname.slice(prefix.length) : '';
  let path: string;
  try {
    path = decodeURIComponent(encoded);
  } catch {
    return new Response(null, { status: 404 });
  }
  if (!INHOUSE_PATH[kind].test(path) || path.split('/').some((s) => s === '..' || s === '.')) return new Response(null, { status: 404 });
  const res = await keepForever({
    cache: runtime?.caches?.default,
    key: u.toString(),
    maxAge: INHOUSE_KEEP_SECONDS,
    waitUntil: waitUntilOf(runtime),
    load: async () => {
      const r = await ognbFetch(runtime, INHOUSE_API[kind] + encoded);
      const type = r?.headers.get('Content-Type') ?? '';
      if (!r?.ok) return r;
      return type.startsWith('image/') ? new Response(await r.arrayBuffer(), { headers: { 'Content-Type': type } }) : null;
    },
  });
  return res?.ok ? res : new Response(null, { status: res?.status === 404 ? 404 : 502 });
}
