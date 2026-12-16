import type { APIRoute } from 'astro';
import { SKIP_COOKIE } from '../../lib/visit';

// 「这台设备不进统计」的开关（统计页上的按钮）：on=1 设上 cookie（一年），否则清掉；回到统计页。
// 只对当前这个主机名生效（正式域名和预览域名各管各的），在哪个站上看首页就在哪个站的后台开。
export const POST: APIRoute = async ({ request, url }) => {
  const on = (await request.formData()).get('on') === '1';
  const secure = url.protocol === 'https:' ? ' Secure;' : '';
  return new Response(null, {
    status: 303,
    headers: {
      Location: '/admin/stats',
      'Set-Cookie': `${SKIP_COOKIE}=${on ? '1' : ''}; Path=/; HttpOnly;${secure} SameSite=Lax; Max-Age=${on ? 31536000 : 0}`,
    },
  });
};
