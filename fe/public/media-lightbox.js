// 相册页、照片页上点图打开的浮层，用开源的 PhotoSwipe（所有者提的），从 jsDelivr 按固定版本加载
// （版本和主机由页面给，放在 #lightbox 的 data-photoswipe 上，components/Lightbox.astro；大陆访客走镜像）：
// - 相册页（pages/album/[id].astro）：点方块或封面，从这一张起左右滑着看相册里的全部照片；
// - 照片页（pages/photo/[id].astro）：点大图，看照片流里这一张和它前后各 50 张（所有者要的，/api/flickr-stream/{照片号}），
//   左边早、右边晚。计数写成「离这一张隔几张（在整个照片流里排第几 / 照片流一共几张）」（所有者定的）：隔几张是这一张为 0，
//   左边 -1 到 -50、右边 1 到 50，到了照片流的头尾就少几张；排第几是最早的为 1。
// 手机上手指滑、双指或双击放大，桌面上左右箭头、键盘左右键；点照片（或下面的标题）进本站的照片页。照片上方贴着图的左右边是拍摄日期和来源
// （全站卡片规范的 MetaRow，#lightbox 里那两份模板），下方是标题，视频在图中间叠播放键（点它也进照片页，视频在那里去 Flickr 播）。
// 浮层开着时浏览器历史里多一条、记着看到第几张：手机上按返回键是关浮层、不是离开页面；从照片页退回来，回到浮层里那一张。
// PhotoSwipe 的主体等要打开时才加载，样式表由这里加，不挡页面首次显示。
// PhotoSwipe 加载不到或者关了 JS，相册页的方块和封面是去照片页的普通链接，照片页的大图是去裸图的链接。不读写浏览器存储。
const setup = document.querySelector('#lightbox');
const PSWP = setup?.dataset.photoswipe;
const metaTemplate = setup?.querySelector('template.meta-photo');
const videoMetaTemplate = setup?.querySelector('template.meta-video') ?? metaTemplate;
const gallery = document.querySelector('.album-thumbs');
const streamLink = document.querySelector('.photo-big-link[data-stream]');

if (PSWP && metaTemplate && (gallery || streamLink)) {
  const { default: PhotoSwipeLightbox } = await import(`${PSWP}/photoswipe-lightbox.esm.min.js`);
  const pswpModule = () => import(`${PSWP}/photoswipe.esm.min.js`);
  const css = document.createElement('link');
  css.rel = 'stylesheet';
  css.href = `${PSWP}/photoswipe.css`;
  document.head.append(css);

  // 照片四周留的地方（px）：上面是 PhotoSwipe 自己的工具栏（计数、放大、关闭，60 高）加日期行，下面是两行标题；
  // 有鼠标的宽屏上左右再让出箭头的位置。手机上照片左右铺满，日期行和标题离屏幕边至少 EDGE。
  const BAR = 60;
  const META = 40;
  const CAPTION = 60;
  const EDGE = 12;
  const padding = (viewport) => {
    const side = viewport.x >= 640 && matchMedia('(hover: hover)').matches ? 64 : 0;
    return { top: BAR + META, bottom: CAPTION, left: side, right: side };
  };

  const cover = document.querySelector('.photo-big-link[data-album-index]');
  const coverImg = cover?.querySelector('img') ?? null;
  let fromCover = false;
  // 这一页自己往历史里压过一条（关的时候退回去）；从历史里恢复出来的浮层没压过，关的时候只把那条改掉。
  let pushed = false;
  // 照片页的照片流：{ total, items }，items 已经是浮层要的样子（地址、尺寸、href、日期、标题、是不是视频、在照片流里排第几）；
  // streamAt 是这一页的照片在 items 里排第几，计数里的「隔几张」按它算。
  let stream = null;
  let streamAt = 0;

  // 每张照片的 href、date、title、video 放在 PhotoSwipe 的这一张的数据上：相册页从方块上读（下面的 domItemData），照片页是照片流里给的。
  const toPhotoPage = () => {
    const href = lightbox.pswp?.currSlide?.data.href;
    if (!href) return;
    // 照片页上翻回到这一页的照片，点它就是关掉浮层。
    if (new URL(href, location.href).pathname === location.pathname) lightbox.pswp.close();
    else location.href = href;
  };

  const lightbox = new PhotoSwipeLightbox({
    ...(gallery ? { gallery, children: 'a.album-thumb' } : {}),
    pswpModule,
    paddingFn: padding,
    bgOpacity: 0.94,
    preload: [1, 2],
    // 照片页的计数自己画（下面 uiRegister 里），不用 PhotoSwipe 那个「第几张 / 一共几张」。
    counter: !streamLink,
    // 点照片（鼠标）、点在照片上（手指）进照片页；手指点在照片外面照旧是显示/隐藏工具栏，鼠标点在外面是关。
    imageClickAction: toPhotoPage,
    tapAction: (_point, e) => {
      if (e.target.classList.contains('pswp__img')) toPhotoPage();
      else lightbox.pswp?.element?.classList.toggle('pswp--ui-visible');
    },
    closeTitle: setup.dataset.tClose,
    zoomTitle: setup.dataset.tZoom,
    arrowPrevTitle: setup.dataset.tPrev,
    arrowNextTitle: setup.dataset.tNext,
    errorMsg: setup.dataset.tError,
    indexIndicatorSep: ' / ',
  });

  lightbox.addFilter('domItemData', (data, _el, a) =>
    Object.assign(data, { href: a.href, date: a.dataset.date, title: a.dataset.title, video: a.dataset.video !== undefined }));

  // 日期行、标题、播放键贴着照片放：照片在不放大时的位置和大小，跟 PhotoSwipe 自己摆图的算法一样（居中在去掉四周留白的区域里）。
  const place = (pswp, ui) => {
    const slide = pswp.currSlide;
    if (!slide || !ui.meta || !ui.caption || !ui.play) return;
    const d = slide.data;
    const pad = padding(pswp.viewportSize);
    const w = slide.width * slide.zoomLevels.initial;
    const h = slide.height * slide.zoomLevels.initial;
    const x = Math.round((slide.panAreaSize.x - w) / 2) + pad.left;
    const y = Math.round((slide.panAreaSize.y - h) / 2) + pad.top;
    const left = Math.max(x, EDGE);
    const width = Math.min(x + w, pswp.viewportSize.x - EDGE) - left;
    // 照片、视频的日期行只差来源前面那个类型图标，这一张跟上一张不是一种就换一份。
    const kind = d.video ? 'video' : 'photo';
    if (ui.metaKind !== kind) {
      ui.meta.replaceChildren((kind === 'video' ? videoMetaTemplate : metaTemplate).content.cloneNode(true));
      ui.metaKind = kind;
    }
    // 带时区的是时刻：交给 local-time.js 按浏览器时区写（改了 data-at 它就动手）。
    const chip = ui.meta.querySelector('.date-chip');
    const date = d.date ?? '';
    chip.textContent = date.slice(0, 10);
    if (date.includes('T')) chip.dataset.at = date;
    else delete chip.dataset.at;
    // 日期行自带的下边距（跟全站卡片一样）就是它跟照片的间距，整块（连边距）的底贴着照片的上沿。
    ui.meta.style.cssText = `left:${left}px;width:${width}px;top:${y - ui.meta.offsetHeight}px`;
    ui.caption.textContent = d.title ?? '';
    ui.caption.href = d.href ?? '';
    ui.caption.hidden = !d.title;
    ui.caption.style.cssText = `left:${left}px;width:${width}px;top:${y + h}px`;
    ui.play.hidden = !d.video;
    ui.play.style.cssText = `left:${x + w / 2}px;top:${y + h / 2}px`;
  };

  lightbox.on('uiRegister', () => {
    const pswp = lightbox.pswp;
    const ui = {};
    pswp.ui.registerElement({ name: 'slide-meta', appendTo: 'root', onInit: (el) => { ui.meta = el; } });
    pswp.ui.registerElement({ name: 'slide-caption', appendTo: 'root', tagName: 'a', onInit: (el) => { ui.caption = el; },
      onClick: (e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        toPhotoPage();
      } });
    pswp.ui.registerElement({ name: 'slide-play', appendTo: 'root', onInit: (el) => { ui.play = el; }, onClick: toPhotoPage,
      html: document.querySelector('#lightbox template.icon-play').innerHTML });
    if (streamLink) {
      pswp.ui.registerElement({ name: 'stream-counter', className: 'pswp__counter', appendTo: 'bar', order: 5,
        onInit: (el) => pswp.on('change', () => {
          el.textContent = `${pswp.currIndex - streamAt}（${stream.items[pswp.currIndex].pos} / ${stream.total}）`;
        }) });
    }
    const update = () => place(pswp, ui);
    pswp.on('change', update);
    pswp.on('resize', update);
    pswp.on('afterInit', update);
  });

  // 从封面打开时，开合的动画从封面那张大图放出来、收回去。
  lightbox.addFilter('thumbEl', (thumbEl, _data, index) =>
    fromCover && coverImg && index === Number(cover.dataset.albumIndex) ? coverImg : thumbEl);

  // 开场动画时垫在大图底下的占位图：PhotoSwipe 拿方块里那张图，宽铺满大图、高按那张图自己的比例。方块是 Flickr 居中裁好的正方形，
  // 照这样横图下面会多出一截放大糊了的方块（大图出来后还要留一秒才撤，看着就是拖影），竖图的位置也对不上。所以占位图框成大图的比例、
  // 方块不变形地居中放进去，正好落在大图里被裁成方块的那一块，大图出来就整个盖住它。从封面打开就垫封面那张（跟大图同比例，已经加载过）。
  lightbox.addFilter('placeholderSrc', (src, content) =>
    fromCover && coverImg && content.index === Number(cover.dataset.albumIndex) ? coverImg.currentSrc : src);
  lightbox.on('contentResize', ({ content, width, height }) => {
    const el = content.placeholder?.element;
    if (el?.tagName !== 'IMG') return;
    el.style.aspectRatio = `${width} / ${height}`;
    el.style.objectFit = 'contain';
  });

  // 浏览器历史：打开时压一条，翻页时把看到第几张记在那一条里；关的时候（Esc、关闭键、点外面）退回去；按返回键是关。
  lightbox.on('beforeOpen', () => {
    if (typeof history.state?.lightboxIndex === 'number') return;
    history.pushState({ lightboxIndex: lightbox.options.index ?? 0 }, '');
    pushed = true;
  });
  lightbox.on('change', () => {
    if (lightbox.pswp) history.replaceState({ lightboxIndex: lightbox.pswp.currIndex }, '');
  });
  lightbox.on('close', () => {
    if (pushed) {
      pushed = false;
      history.back();
    } else history.replaceState(null, '');
  });
  lightbox.on('destroy', () => {
    fromCover = false;
    lightbox.options.showHideAnimationType = 'zoom';
  });
  addEventListener('popstate', (e) => {
    if (lightbox.pswp && typeof e.state?.lightboxIndex !== 'number') {
      pushed = false;
      lightbox.pswp.close();
    }
  });

  cover?.addEventListener('click', (e) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    fromCover = true;
    lightbox.loadAndOpen(Number(cover.dataset.albumIndex));
  });
  // 照片页：照片流指到大图上（手机上是手指按下）、或用键盘移到它上面时就去取，连同 PhotoSwipe 的主体，点下去的时候多半已经到了。
  // 取不到（ognb 够不着又没有缓存）就照链接本来的样子去看裸图。开场动画从页面上这张大图放出来，占位图也垫它。
  let loading = null;
  const loadStream = () => {
    loading ??= fetch(streamLink.dataset.stream)
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null)
      .then((s) => {
        if (!s?.items?.length) loading = null;
        return s?.items?.length ? s : null;
      });
    return loading;
  };
  const openStream = async (index) => {
    const s = await loadStream();
    if (!s) return false;
    stream = s;
    const img = streamLink.querySelector('img');
    const at = s.items.findIndex((x) => x.id === streamLink.dataset.id);
    streamAt = Math.max(at, 0);
    const slides = s.items.map((x, i) => (i === at ? { ...x, element: img, msrc: img.currentSrc } : x));
    lightbox.loadAndOpen(index ?? streamAt, slides);
    return true;
  };
  if (streamLink) {
    const warm = () => {
      loadStream();
      pswpModule();
    };
    streamLink.addEventListener('pointerenter', warm, { once: true });
    streamLink.addEventListener('focus', warm, { once: true });
    streamLink.addEventListener('click', (e) => {
      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      openStream().then((ok) => { if (!ok) location.href = streamLink.href; });
    });
  }

  lightbox.init();

  // 从照片页退回来（浏览器没留着原来的页面时）：回到浮层里那一张，淡入，不从图上放出来。
  if (typeof history.state?.lightboxIndex === 'number') {
    lightbox.options.showHideAnimationType = 'fade';
    if (!streamLink) lightbox.loadAndOpen(history.state.lightboxIndex);
    else if (!(await openStream(history.state.lightboxIndex))) {
      lightbox.options.showHideAnimationType = 'zoom';
      history.replaceState(null, '');
    }
  }
}
