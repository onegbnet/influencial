// 照片页 /photo/{id}、相册页 /album/{id}、裸图 /image/{id}、/image/{id}/{尺寸} 按 id 的格式认数据源（照 IvyPress 的做法）：
// 8 位以内的数字是 Piwigo（照片号、相册号，从 1 数起），9 位以上是 Flickr（最小的照片号 9 位、相册号 17 位；Piwigo 的编号上限是
// 16777215，撞不上），其余 10–14 位字母数字和 _- 是 Instagram 的 shortcode
// （只有照片页 /photo/{shortcode} 认，大陆访客看不到）。认不出来的返回 null，页面回 404。

export type MediaSource = 'flickr' | 'piwigo' | 'instagram';

const PIWIGO_ID = /^[1-9]\d{0,7}$/;
const FLICKR_ID = /^\d{9,20}$/;
const INSTAGRAM = /^[A-Za-z0-9_-]{10,14}$/;

export function mediaSource(id: string): MediaSource | null {
  if (PIWIGO_ID.test(id)) return 'piwigo';
  if (FLICKR_ID.test(id)) return 'flickr';
  if (INSTAGRAM.test(id)) return 'instagram';
  return null;
}

// 裸图 /image/{id}/{尺寸} 的尺寸，从小到大（所有者定的，大小都是 Flickr 的含义）：square 是 150 的方图（Flickr 的 large-square），
// 其余按长边：thumbnail 100、small 240、320、400、medium 500、640、800、large 1024、1600、2048；不给原图。
// 简写是 Flickr「全部尺寸」页地址里的字母（也是 ognb 接口里各档的键名），全名是 Flickr 的英文叫法小写、空格换连字符。
export const FLICKR_IMG_SIZES = [
  { key: 'sq', name: 'square' },
  { key: 't', name: 'thumbnail' },
  { key: 's', name: 'small' },
  { key: 'n', name: 'small-320' },
  { key: 'w', name: 'small-400' },
  { key: 'm', name: 'medium' },
  { key: 'z', name: 'medium-640' },
  { key: 'c', name: 'medium-800' },
  { key: 'l', name: 'large' },
  { key: 'h', name: 'large-1600' },
  { key: 'k', name: 'large-2048' },
] as const;

export type FlickrImgSize = (typeof FLICKR_IMG_SIZES)[number]['key'];

// 旧站（IvyPress）认的尺寸别名，去掉空格、连字符、下划线后比。
const SIZE_ALIASES: Record<FlickrImgSize, readonly string[]> = {
  sq: ['sq', 'square', '75', 'square75', 'sq75', 'q', 'largesquare', '150', 'square150', 'sq150'],
  t: ['t', 'thumbnail', 'thumb', '100'],
  s: ['s', 'small', '240', 'small240', 's240'],
  n: ['n', '320', 'small320', 's320'],
  w: ['w', '400', 'small400', 's400'],
  m: ['m', 'medium', '500', 'medium500', 'm500'],
  z: ['z', '640', 'medium640', 'm640'],
  c: ['c', '800', 'medium800', 'm800'],
  l: ['l', 'large', 'b', '1024', 'large1024', 'l1024'],
  h: ['h', '1600', 'large1600', 'l1600', 'medium1600', 'm1600'],
  k: ['k', '2048', 'large2048', 'l2048', 'medium2048', 'm2048'],
};
// 旧链接里要原图、3K 以上的：本站不给，改给这张照片有的最大一档（到 k 为止）。
const LARGEST_ALIASES = ['max', 'o', 'original', 'orig', '3k', 'x3k', '3072', '4k', 'x4k', '4096', '5k', 'x5k', '5120', '6k', 'x6k', '6000'];

export type ImageSizeParam = FlickrImgSize | 'max';

// 地址里的尺寸 → 简写（'max' 是「有的最大一档」）；不认识的返回 null。
export function imageSizeParam(param: string): ImageSizeParam | null {
  const p = param.toLowerCase().replace(/[ _-]|%20/g, '');
  if (LARGEST_ALIASES.includes(p)) return 'max';
  return FLICKR_IMG_SIZES.find((s) => SIZE_ALIASES[s.key].includes(p))?.key ?? null;
}

// 旧站的图床代理地址 /image/{服务器号}/{照片号}_{secret}[_{尺寸后缀}].jpg → 照片号和本站的尺寸。
// 图床的文件后缀跟尺寸简写不是一回事：_s 是 sq，_m 是 s，没有后缀是 m，_b 是 l。
const FILE_SUFFIX: Record<string, ImageSizeParam> = {
  s: 'sq', q: 'sq', t: 't', m: 's', n: 'n', w: 'w', '': 'm', z: 'z', c: 'c', b: 'l', h: 'h', k: 'k',
  o: 'max', '3k': 'max', '4k': 'max', '5k': 'max', '6k': 'max',
};

export function legacyImageFile(server: string, file: string): { id: string; size: ImageSizeParam } | null {
  const m = /^(\d+)_[0-9a-f]+(?:_([a-z0-9]+))?\.jpg$/.exec(file);
  const size = m && FILE_SUFFIX[m[2] ?? ''];
  return /^\d+$/.test(server) && m && size ? { id: m[1], size } : null;
}

// 默认档：不写尺寸的 /image/{id} 给这一档，页面上的大图（照片页、相册封面、灯箱）也最大用到它（所有者定的 l，1024）。
// 更大的 h、k 两档写明尺寸才给。还在 Flickr 图床上的照片，这两档图床不让 Cloudflare 的机房 IP 下载（回 429），取不到就往小退。
export const FLICKR_DEFAULT_IMG_SIZE: FlickrImgSize = 'l';

// 照片的默认档：默认档和比它小的里面，照片有的最大那档（一般就是默认档）。
export function defaultImgSize(available: (size: FlickrImgSize) => boolean): FlickrImgSize | null {
  for (let i = FLICKR_IMG_SIZES.findIndex((s) => s.key === FLICKR_DEFAULT_IMG_SIZE); i >= 0; i--) {
    if (available(FLICKR_IMG_SIZES[i].key)) return FLICKR_IMG_SIZES[i].key;
  }
  return null;
}

// 照片、视频的授权协议（Piwigo 里记的代号）。不认识的代号不显示；名字在界面文字表里（license.代号），协议页在 lib/to.ts。
export const LICENSES = new Set(['by-sa-4.0']);
