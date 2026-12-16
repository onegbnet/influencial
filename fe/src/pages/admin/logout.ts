import type { APIRoute } from 'astro';
import { ADMIN_COOKIE } from '../../lib/admin';

// 退出后台：清掉门锁 cookie（属性跟 ccs lock 模块发的一致：Path=/、HttpOnly、SameSite=Strict，https 下带 Secure），回到锁页。
export const POST: APIRoute = ({ url }) => new Response(null, {
  status: 303,
  headers: {
    Location: '/admin',
    'Set-Cookie': `${ADMIN_COOKIE}=; Path=/; HttpOnly;${url.protocol === 'https:' ? ' Secure;' : ''} SameSite=Strict; Max-Age=0`,
  },
});
