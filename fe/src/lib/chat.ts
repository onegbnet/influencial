// 网站上的对话框（所有者 2026-11-27 要的）在本站服务端的一半：页面上的脚本（public/chat.js）只跟 /api/chat 说话，
// 这里带上对话暗号、访客 IP 和地区转给 ognb（POST/GET /v1/admin/chat，管理令牌），ognb 存进这个站点的库、经 Telegram 机器人
// 转给所有者（be/app/chat.py）。访客不用 Telegram 帐号，不分地区（所有者定的）；开始对话时可以留名字和 Email（所有者 2026-11-28 要的，都不强制）。
//
// 对话暗号放在 cookie 里，访客换一页、隔天再来都接得上（所有者 2026-11-27 定的）：只在 /api/chat 下发、HttpOnly，
// 页面上的脚本读不到也不用读，它本身不碰浏览器存储。暗号是 ognb 开新对话时给的，ognb 那边只存它的 sha256。

export const CHAT_COOKIE = 'ogn_chat';
const COOKIE_PATH = '/api/chat';
const COOKIE_DAYS = 180;
const TOKEN_RE = /^[A-Za-z0-9_-]{20,100}$/;

export interface ChatMessage {
  from: 'me' | 'owner';
  text: string;
  /** Unix 秒 */
  at: number;
}

export function chatToken(request: Request): string | null {
  const m = (request.headers.get('Cookie') ?? '').match(new RegExp(`(?:^|;\\s*)${CHAT_COOKIE}=([^;]*)`));
  return m && TOKEN_RE.test(m[1]) ? m[1] : null;
}

// 写进 cookie（token 是 null 就是删掉）。本地 http 调试时不加 Secure，不然浏览器不收。
export function chatCookie(token: string | null, secure: boolean): string {
  const attrs = [`Path=${COOKIE_PATH}`, 'HttpOnly', 'SameSite=Lax', ...(secure ? ['Secure'] : [])];
  return token
    ? [`${CHAT_COOKIE}=${token}`, `Max-Age=${COOKIE_DAYS * 86400}`, ...attrs].join('; ')
    : [`${CHAT_COOKIE}=`, 'Max-Age=0', ...attrs].join('; ');
}

// 给所有者看的地区：Cloudflare 给的国家码换成中文名（认不出就原样给，XX 是 Cloudflare 也不知道）。
export function placeName(country: unknown): string {
  if (typeof country !== 'string' || !/^[A-Z0-9]{2}$/.test(country) || country === 'XX') return '';
  if (country === 'T1') return 'Tor';
  try {
    return new Intl.DisplayNames(['zh-CN'], { type: 'region' }).of(country) ?? country;
  } catch {
    return country;
  }
}
