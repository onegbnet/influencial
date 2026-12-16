// 首页就地换一批，不整页刷新：点站点 logo「换一批」换掉整个 <main>（所有者 2026-11-24 要的）；点某一栏标题右边的「更多」只换那一栏
// （所有者 2026-11-26 要的，链接上 data-refresh="<栏目>"，对应 <section data-section="<栏目>">；作品、兴趣两栏的「更多」是去豆瓣人物页、GitHub 的普通链接，不经这里）。
// 向服务端要一份新渲染的首页（带 X-Home-Refresh 头：这次请求不记一次访问——换一批不是新的访问，见 lib/visit.ts；
// 头里放着这一页自己的访问编号，服务端把这一批展示的项目记在那次访问名下；只换一栏时带 ?section=<栏目>，服务端只记那一栏的展示），
// 把新页面里对应的部分换进来，网址、浏览器历史都不动。换进来的横滑行要重新接上箭头（ccs 的 ScrollRow.attach）。
// 请求失败或认不出新页面就退回成普通链接的整页刷新。点击用事件委托：链接本身就在被换掉的那一块里。关了 JS 它们就是去首页的普通链接。
// 不读写浏览器存储。
let busy = false;

addEventListener('click', async (e) => {
  const link = e.target instanceof Element ? e.target.closest('a[data-refresh]') : null;
  if (!link || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  if (busy) return;
  busy = true;
  link.setAttribute('aria-busy', 'true');
  const section = link.dataset.refresh;
  try {
    const visit = document.querySelector('script[data-visit]')?.dataset.visit;
    const url = new URL(link.getAttribute('href') || '/', location.href);
    if (section) url.searchParams.set('section', section);
    const res = await fetch(url, { headers: { 'X-Home-Refresh': visit || '1' }, cache: 'no-store' });
    if (!res.ok) throw new Error(String(res.status));
    const doc = new DOMParser().parseFromString(await res.text(), 'text/html');
    if (section) {
      const sel = `section[data-section="${CSS.escape(section)}"]`;
      const next = doc.querySelector(sel);
      const cur = document.querySelector(sel);
      if (!next || !cur) throw new Error('no section');
      const focused = cur.contains(document.activeElement);
      const fresh = document.importNode(next, true);
      cur.replaceWith(fresh);
      for (const row of fresh.querySelectorAll('.scroll-row')) window.ScrollRow?.attach(row);
      // 用键盘点的，焦点留在新换上来的「更多」上，免得掉回页面开头。
      if (focused) fresh.querySelector('a[data-refresh]')?.focus();
    } else {
      const next = doc.querySelector('main');
      const main = document.querySelector('main');
      if (!next || !main) throw new Error('no main');
      main.replaceChildren(...[...next.childNodes].map((n) => document.importNode(n, true)));
      for (const row of main.querySelectorAll('.scroll-row')) window.ScrollRow?.attach(row);
      scrollTo({ top: 0, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    }
  } catch {
    location.reload();
  } finally {
    busy = false;
    link.removeAttribute('aria-busy');
  }
});
