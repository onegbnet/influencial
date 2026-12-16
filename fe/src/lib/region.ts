// 判断当前请求是否来自中国大陆。首页各栏按地区去掉看不到的条目在后端做（ognb 的 selection.for_region，条目上的 region）；这里给的是别的页面用的判断。
//
// 判断依据是 Cloudflare 在 Workers 运行时请求里自带的 cf.country
// （ISO 3166-1 alpha-2），不接第三方 GeoIP 服务：这个站本来就跑在
// Cloudflare Pages 的 Workers 运行时上，这个字段零成本、随请求自带。
// 只认 'CN'——香港/澳门/台湾在这套编码里是各自独立的码（HK/MO/TW），
// 不算进"大陆"范围。局限：判断依据是访客的出口 IP，用代理/VPN 的访客
// 会被当成 IP 实际所在的地区，这是所有基于 IP 的地理判断共有的局限，
// 没有更可靠的替代方案。
export function isMainlandChina(cfCountry: string | undefined): boolean {
  return cfCountry === 'CN';
}
