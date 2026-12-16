// 联邦中枢（spec/README.md 第 8 节）跟各站用同一套前端，按访问的主机名分；主机名在实例配置里（instance.hub）。
import instance from './instance.ts';

export const HUB_HOSTS: string[] = instance.hub.hosts;
export const isHubHost = (hostname: string) => HUB_HOSTS.includes(hostname);

// 中枢上有的地址，别的一律 404（网站的页面、后台、接口都不在中枢上）。/ 是中枢首页（pages/hub.astro），/api/prefs 给右侧菜单换语言、明暗。
export const HUB_PATHS = ['/', '/ns', '/robots.txt', '/api/prefs'];

// 中枢这个域名以前放过别的东西的话，那些旧地址跳到它现在的地方（instance.hub.moved）。
export function movedRedirect(url: URL): string | null {
  const moved = instance.hub.moved;
  return moved && moved.paths.test(url.pathname) ? moved.origin + url.pathname + url.search : null;
}

// 中枢首页列出的站：联邦里的各站，站名的界面文字键。
export const HUB_SITES: { host: string; nameKey: string }[] = instance.hub.sites;
