// 站点标识（logo、favicon、apple-touch-icon）：用哪几个文件由实例配置定（instance.brand），在 jsDelivr 上的大陆访客走镜像。
import { assetUrl } from './brand-url.mjs';
import { jsdelivrHost } from './cdn';
import instance from './instance';

export function brandUrl(cf: { country?: unknown } | undefined, file: 'logo' | 'favicon' | 'appleTouchIcon'): string {
  return assetUrl(instance.brand[file], jsdelivrHost(cf));
}
