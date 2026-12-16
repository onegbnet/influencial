// 实例配置里的品牌图（instance.brand）变成地址。构建脚本（scripts/lock-page.mjs）和页面（brand.ts）共用。
import { makeCcsAssetUrl } from '../../../../ccs/mjs/runtime/ccs-assets.mjs';

export function assetUrl(value, host) {
  if (value.startsWith('ccs-asset:')) return makeCcsAssetUrl(host, value.slice('ccs-asset:'.length));
  return value.startsWith('/') ? value : `https://${host}/${value}`;
}
