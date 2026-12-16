// 页面上的时刻按浏览器的时区显示（所有者定的）。服务端先按北京时间写出来（关了脚本看到的就是它），带 data-at 的元素在这里改写。
// data-form：不写是年-月-日，md 是月-日，minute 到分钟。后来插进页面或改了 data-at 的（首页「换一批」、照片浮层）一样处理。
const two = (n) => String(n).padStart(2, '0');

function localize(el) {
  const d = new Date(el.dataset.at);
  if (Number.isNaN(d.getTime())) return;
  const year = String(d.getFullYear());
  const month = `-${two(d.getMonth() + 1)}`;
  const day = `-${two(d.getDate())}`;
  // 卡片的日期块分三段（放不下时先藏日、再藏月，见 components/MetaRow.astro），分段改写。
  const m = el.querySelector('.date-month');
  const dd = el.querySelector('.date-day');
  if (m && dd) {
    el.firstChild.nodeValue = year;
    m.textContent = month;
    dd.textContent = day;
    return;
  }
  const form = el.dataset.form;
  const text = form === 'md' ? `${month}${day}`.slice(1)
    : form === 'minute' ? `${year}${month}${day} ${two(d.getHours())}:${two(d.getMinutes())}`
      : `${year}${month}${day}`;
  // 下拉框的选项里放不了子元素：时间后面的文字写在 data-rest 里。
  el.textContent = text + (el.dataset.rest ?? '');
}

function within(node) {
  if (node.matches('[data-at]')) localize(node);
  node.querySelectorAll('[data-at]').forEach(localize);
}

within(document.documentElement);
new MutationObserver((records) => {
  for (const r of records) {
    if (r.type === 'attributes') localize(r.target);
    else r.addedNodes.forEach((n) => n.nodeType === Node.ELEMENT_NODE && within(n));
  }
}).observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-at'] });
