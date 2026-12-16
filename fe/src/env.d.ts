/// <reference types="astro/client" />

type Runtime = import('@astrojs/cloudflare').Runtime;

declare namespace App {
  interface Locals extends Runtime {
    // 这次页面访问的统计编号（middleware.ts 记下这次访问时生成），页面上的统计脚本带着它回报（lib/visit.ts）。
    visitId?: string;
    // 首页已经把这次访问跟展示一起发出去了，middleware 不用再记。
    visitSent?: boolean;
    // 跳转表里标了 direct 的去站外链接：回的是 302 不是页面，middleware 照样记一次访问。
    countRedirect?: boolean;
    // 这次请求的界面语言和取文字的函数（middleware.ts 定，i18n/index.ts）。
    lang: string;
    t: import('./i18n/index').Translate;
    // photo 页认出 Instagram 的 shortcode 后在 rewrite 前做的记号，ig 页只认带它的请求（pages/ig/[id].astro）。
    instagramPhoto?: boolean;
    // 首页向 ognb 要现场选取的结果没要到，rewrite 到出错页前做的记号，出错页只认带它的请求（pages/home-unavailable.astro）。
    homeUnavailable?: boolean;
    // 这次请求是联邦中枢的（middleware.ts 按主机名认，lib/hub.ts）：中枢首页、词表只认带它的请求，Base 换成中枢的样子。
    hub?: boolean;
  }
}
