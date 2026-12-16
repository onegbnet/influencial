// 右侧菜单里的界面语言选择（layouts/Base.astro、i18n/）：选了就经 /api/prefs 记进 lang cookie，再整页刷新，
// 服务端按新语言渲染。不读写浏览器存储。没有脚本时这一项不出现。
const select = document.getElementById('lang-select');
if (select) {
  select.closest('.edge-menu-item').hidden = false;
  select.addEventListener('change', async () => {
    try {
      const r = await fetch('/api/prefs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ lang: select.value }) });
      if (r.ok) location.reload();
    } catch (e) {
      console.error('lang persist:', e);
    }
  });
}
