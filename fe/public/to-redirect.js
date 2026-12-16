// 跳转页（src/pages/to/[...path].astro）的自动跳转：停 data-delay 毫秒，跳到「正在去往」那个链接的地址。
// 不用 <meta http-equiv="refresh">，它只认整秒；那个只放在 <noscript> 里给关了 JS 的浏览器兜底。
// 用 replace：从目标站按返回键直接回首页，不会落回跳转页再被送走一次。
const link = document.querySelector('.going-text a');
const delay = Number(document.querySelector('.going')?.dataset.delay ?? 0);
if (link) setTimeout(() => location.replace(link.href), delay);
