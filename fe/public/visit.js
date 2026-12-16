// 访问统计的页面脚本（改自本机 logflare 的 count.js，后者改自 GoatCounter，ISC 授权）。
// 渲染页面时服务端已经记下了这次访问（见 src/lib/visit.ts），这里只带着那一条的编号回报服务端看不到的：
// 屏幕宽度、触屏点数（认 iPad 用）、是不是自动化浏览器、页面标题，以及离开时的停留秒数。所以这个脚本被挡掉，
// 访问照样有记录；没被挡也只补同一条，不重复计数。不读写浏览器存储。
(function () {
  var me = document.querySelector('script[data-visit]');
  var id = me && me.dataset.visit;
  if (!id) return;
  // 被别的网站嵌进框里的不报（logflare 同样的过滤）。
  try { if (window.top !== window.self) return; } catch (e) { return; }

  function send(data) {
    data.id = id;
    var body = JSON.stringify(data);
    if (!(navigator.sendBeacon && navigator.sendBeacon('/api/visit', body))) {
      fetch('/api/visit', { method: 'POST', body: body, keepalive: true }).catch(function () {});
    }
  }

  // 自动化浏览器（logflare 的 is_bot，代码沿用：150 起）。认出来的这次访问不进统计。
  function bot() {
    var w = window, d = document;
    if (w.callPhantom || w._phantom || w.phantom) return 150;
    if (w.__nightmare) return 151;
    if (d.__selenium_unwrapped || d.__webdriver_evaluate || d.__driver_evaluate) return 152;
    if (navigator.webdriver) return 153;
    return 0;
  }

  var start = 0;
  var left = false;
  function report() {
    send({ s: window.screen.width, tp: navigator.maxTouchPoints || 0, b: bot(), t: document.title });
    start = Date.now();
  }
  // 第一次离开（页面隐藏）时报停留秒数，跟 logflare 一样只报一次。
  function leave() {
    if (left || !start) return;
    left = true;
    var d = Math.round((Date.now() - start) / 1000);
    if (d >= 1 && d <= 86400) send({ d: d });
  }

  // 只在页面真被看到时报：后台打开、预渲染的页面等它显示出来再报。
  if (document.visibilityState === 'visible') report();
  else {
    document.addEventListener('visibilitychange', function onShow() {
      if (document.visibilityState !== 'visible') return;
      document.removeEventListener('visibilitychange', onShow);
      report();
    });
  }
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') leave();
  });
  window.addEventListener('pagehide', leave);
})();
