// 给搜索引擎看的：预览站（*.pages.dev）一律不给收录（所有者定的），正式站的页面和裸图 /image/… 照常收录。

// 预览站：<分支>.<项目>.pages.dev，以及每次发布另有的 <编号>.<项目>.pages.dev。
export function isPreviewHost(hostname: string): boolean {
  return hostname === 'pages.dev' || hostname.endsWith('.pages.dev');
}

// /robots.txt（pages/robots.txt.ts）：预览站整站不让爬；正式站只挡后台和接口（跳转页 /to/… 自己带 noindex）。
export function robotsTxt(hostname: string): string {
  return isPreviewHost(hostname)
    ? 'User-agent: *\nDisallow: /\n'
    : 'User-agent: *\nDisallow: /admin\nDisallow: /api/\n';
}
