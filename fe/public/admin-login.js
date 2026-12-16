// 后台 B站扫码登录页（src/pages/admin/login/bilibili.astro）：把抓取进程给的登录地址画成二维码，每两秒问一次进展。
// 成了就回仪表盘的 B站那一条；过期了给「换一个二维码」。本站 CSP 不放行内联脚本，所以单独放在这里。
(function () {
  var root = document.getElementById('qr-login');
  if (!root) return;
  var box = document.getElementById('qr-box');
  var state = document.getElementById('qr-state');
  var again = document.getElementById('qr-again');
  var id = root.getAttribute('data-id');
  var url = root.getAttribute('data-url');

  if (typeof qrcode === 'function') {
    var qr = qrcode(0, 'M');
    qr.addData(url);
    qr.make();
    box.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 0, scalable: true });
  } else {
    state.textContent = '二维码画不出来（画图的库没加载到），刷新一下试试。';
    return;
  }

  var TEXT = { waiting: '等你扫码…', scanned: '扫好了，在手机上点确认登录。' };
  var stopped = false;
  function stop(text, showAgain) {
    stopped = true;
    state.textContent = text;
    if (showAgain) again.hidden = false;
  }
  function poll() {
    if (stopped) return;
    fetch('/admin/api/login-bilibili/' + encodeURIComponent(id), { cache: 'no-store' })
      .then(function (r) { return r.json().then(function (b) { return { ok: r.ok, body: b }; }); })
      .then(function (res) {
        var b = res.body || {};
        if (!res.ok) return stop('问不到进展（' + (b.message || b.error || '出错了') + '），换一个二维码再试。', true);
        if (b.state === 'done') {
          stop('登录好了（UID ' + b.account + '），回仪表盘…', false);
          box.style.opacity = '.3';
          setTimeout(function () { location.href = '/admin#bilibili-cookie'; }, 1500);
          return;
        }
        if (b.state === 'expired') return stop('二维码过期了。', true);
        state.textContent = TEXT[b.state] || '…';
        setTimeout(poll, 2000);
      })
      .catch(function () { setTimeout(poll, 4000); });
  }
  setTimeout(poll, 2000);
})();
