// jsDelivr 上的东西（ccs 浏览器模块、相册浮层的 PhotoSwipe、后台统计页的画图库和地图数据、后台锁页）按访客在哪选主机：
// 大陆访客走镜像、其余走 jsDelivr 本站——照 ccs 的规矩，主机名和怎么选都在 ccs/mjs/runtime/jsdelivr.mjs，镜像换地址只改那一处。
// 判断大陆跟 lib/region.ts 一样看 Cloudflare 请求自带的 cf.country。
import { HOST_CN, HOST_DEFAULT, selectJsdelivrCdnHost } from '../../../../ccs/mjs/runtime/jsdelivr.mjs';

export function jsdelivrHost(cf: { country?: unknown } | undefined): string {
  return selectJsdelivrCdnHost({ cf });
}

// CSP 里要放行的两个主机（middleware.ts）。
export const JSDELIVR_ORIGINS = `https://${HOST_DEFAULT} https://${HOST_CN}`;
