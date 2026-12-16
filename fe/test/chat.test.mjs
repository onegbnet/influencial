// 测 src/lib/chat.ts：留言框的对话暗号从 cookie 里读、写回去的 cookie 只在 /api/chat 下且页面脚本读不到，地区写成中文。不联网。
// 用法（在 fe/ 下）：node --experimental-strip-types test/chat.test.mjs
import { CHAT_COOKIE, chatCookie, chatToken, placeName } from '../src/lib/chat.ts';
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };
const req = (cookie) => new Request('https://example.org/api/chat', { headers: cookie ? { Cookie: cookie } : {} });

const T = 'rpR4djWvKpY2XE-cyXktrjZYQd4NBn0-H1N-jeFvPRA';
ok(chatToken(req(`theme=dark; ${CHAT_COOKIE}=${T}; x=1`)) === T, 'token read among other cookies');
ok(chatToken(req(`${CHAT_COOKIE}=${T}`)) === T, 'token as the only cookie');
ok(chatToken(req(null)) === null && chatToken(req('theme=dark')) === null, 'no cookie -> null');
ok(chatToken(req(`${CHAT_COOKIE}=short`)) === null && chatToken(req(`${CHAT_COOKIE}=${T}%3B`)) === null && chatToken(req(`x${CHAT_COOKIE}=${T}`)) === null,
   'malformed or look-alike cookie ignored');

const set = chatCookie(T, true);
ok(set.startsWith(`${CHAT_COOKIE}=${T}; `) && /Path=\/api\/chat/.test(set) && /HttpOnly/.test(set) && /SameSite=Lax/.test(set) && /Secure/.test(set)
   && /Max-Age=15552000/.test(set), `cookie scoped to /api/chat, HttpOnly, 180 days: ${set}`);
ok(!/Secure/.test(chatCookie(T, false)), 'no Secure over plain http (local dev)');
const clear = chatCookie(null, true);
ok(clear.startsWith(`${CHAT_COOKIE}=; `) && /Max-Age=0/.test(clear) && /Path=\/api\/chat/.test(clear), 'clearing cookie');

ok(placeName('US') === '美国' && placeName('JP') === '日本' && placeName('HK') === '中国香港特别行政区', `country in Chinese: ${placeName('HK')}`);
ok(placeName('XX') === '' && placeName(undefined) === '' && placeName('usa') === '' && placeName('T1') === 'Tor', 'unknown, missing, bad, Tor');

if (fails) process.exit(1);
