// 示例配置：复制到 instance/ 再改成自己的。这一套安装自己的东西：名字、域名、账号、品牌。产品代码里不写这些，都从这里取（src/lib/instance.ts）。
// 改了要重新构建、发布前端。
export default {
  // 站名（界面文字里的 {site}）和站长（{person}，也是 logo 的替代文字）。
  site: 'EXAMPLE.ORG',
  person: 'Site Owner',
  domain: 'example.org',
  email: 'hi@example.org',
  // 后端 接口的地址（环境变量 INFLUENCIAL_API_BASE 优先）。
  api: 'https://api.example.org',
  adminName: '示例的世界',
  // logo 和图标：'ccs-asset:…' 是 ccs 资产包里的文件，'/…' 是 public/ 下的文件，别的当 jsDelivr 上的路径。
  brand: {
    logo: '/logo.svg',
    favicon: '/logo.svg',
    appleTouchIcon: '/logo.svg',
  },
  // 跳转页要拼外站地址用的公开账号号，跟 后端 的 config.json 里是同一批。
  accounts: {
    bilibiliMid: '200000002',
    githubOrg: 'exampleorg',
    doubanPersonage: '10000001',
  },
  // 页脚「建站手记」链到哪个站点的文章列表；null 就不放。
  journalPath: '/journal',
  // 后台「站外统计」里链到的 Umami；null 就不放链接。
  analyticsUrl: 'https://analytics.example.org',
  // 联邦中枢：按这些主机名认（跟网站同一份前端）。
  hub: {
    name: 'example.org',
    hosts: ['example.org', 'hub.example.pages.dev'],
    sites: [{ host: 'site.example', nameKey: 'site.name' }],
    // 中枢这个域名以前放过别的东西的话，那些旧路径跳到哪：{ origin, paths（正则）}；没有就写 null。
    moved: {
      origin: 'https://social.example.org',
      paths: /^\/(?:(?:~neodb~|book|movie|tv|album|game|podcast|performance|person|organization|collection|review|p|m|discover)\/|@[^/]+\/posts\/)/,
    },
  },
  // 盖掉语言表里的句子（某种语言的站名、描述不想用通用写法时），例如 { 'zh-cn': { 'site.name': '我的站' } }。
  text: {},
};
