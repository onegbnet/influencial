// 后台统计页（src/pages/admin/stats.astro）的交互，从本机 logflare 的统计页脚本（src/views/analytics.mjs）搬来，
// 逻辑照它：时间范围（含自定义和「截至某时的前 24 小时」）、裁掉没数据的时段、指标卡片、趋势图 / 世界地图、
// 四个面板（可展开明细、UV/PV 切换）、周热力图、会话列表、页面流转图。改的地方：初始数据从页面里的 JSON 块读
// （本站 CSP 不放行内联脚本）；显示隐藏用 hidden 属性；颜色全读本站的配色变量（黑白灰）；文字中文；
// 多一个「只算跑了脚本的访问」开关（每个查询带 js=1）。数据接口是 /admin/api/stats（转给 ognb）。
(function () {
  'use strict';
  var cfg = {};
  try { cfg = JSON.parse(document.getElementById('stats-config').textContent); } catch (e) { return; }
  var labels = cfg.labels || {};
  var i18n = cfg.i18n || {};
  var cdnHost = cfg.cdn || 'cdn.jsdelivr.net';
  var minTimestamp = cfg.minTs || '';
  var maxTimestamp = cfg.maxTs || '';

  function $(id) { return document.getElementById(id); }
  function show(id, on) { $(id).hidden = !on; }

  // 本站配色（styles/tokens.css）：图表的颜色都从这里取，深浅模式跟着变。
  var css = getComputedStyle(document.documentElement);
  function token(name, fallback) { return (css.getPropertyValue(name) || '').trim() || fallback; }
  var INK = token('--ink', '#1a1a18'), MUTED = token('--muted', '#6b6b66'), RULE = token('--rule', '#e4e4e0');
  function alpha(hex, a) {
    var m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})/i.exec(hex);
    return m ? 'rgba(' + parseInt(m[1], 16) + ',' + parseInt(m[2], 16) + ',' + parseInt(m[3], 16) + ',' + a + ')' : hex;
  }

  var period = '7d';
  var chartInstance = null;
  var jsOnly = false;

  // ---- 时间范围：本地时间的日界换成 UTC 时间戳；跟有数据的范围求交，裁掉没数据的时段（logflare 的修边函数） ----
  function toLocalDateStr(d) { return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); }
  function localMidnight(dateStr) { return new Date(dateStr + 'T00:00:00'); }
  function localEndOfDay(dateStr) { return new Date(dateStr + 'T23:59:59.999'); }
  function trimTimestamp(ts, min, max) {
    if (min && max && min > max) { var t = min; min = max; max = t; }
    var trimmed = false;
    if (min && ts < min) { ts = min; trimmed = true; }
    if (max && ts > max) { ts = max; trimmed = true; }
    return { value: ts, trimmed: trimmed };
  }
  function trimTimestampRange(start, end, min, max) {
    if (min && max && min > max) { var t = min; min = max; max = t; }
    if (start > end) { var t2 = start; start = end; end = t2; }
    var s = trimTimestamp(start, min, max), e = trimTimestamp(end, min, max);
    return { start: s.value, end: e.value, trimmed: s.trimmed || e.trimmed };
  }
  function intersectRange(a, b) {
    var start = a.start > b.start ? a.start : b.start;
    var end = a.end < b.end ? a.end : b.end;
    return start > end ? null : { start: start, end: end };
  }
  function timestampDiff(start, end) {
    if (start > end) { var t = start; start = end; end = t; }
    return Math.abs(new Date(end) - new Date(start)) / 1000;
  }

  var nowTimestamp = new Date().toISOString();
  var customStart = null, customEnd = null;

  function getRawRange(p) {
    if (p === 'custom' && customStart && customEnd) {
      var cs = customStart, ce = customEnd;
      if (cs > ce) { var t = cs; cs = ce; ce = t; }
      if (cs === ce && check24hEl && check24hEl.checked) {
        var h = parseInt(hour24hEl.value, 10) || 1;
        return {
          start: new Date(localMidnight(ce).getTime() + h * 3600000 - 86400000).toISOString(),
          end: new Date(localMidnight(ce).getTime() + h * 3600000 - 1).toISOString(),
        };
      }
      return { start: localMidnight(cs).toISOString(), end: localEndOfDay(ce).toISOString() };
    }
    var now = new Date(), localEnd = now, localStart;
    switch (p) {
      case 'today': localStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()); break;
      case 'yesterday':
        localStart = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
        localEnd = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 23, 59, 59, 999);
        break;
      case '24h': localStart = new Date(now - 86400000); break;
      case '30d': localStart = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 29); break;
      case '90d': localStart = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 89); break;
      default: localStart = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 6);
    }
    return { start: localStart.toISOString(), end: localEnd.toISOString() };
  }

  // ---- 名字的显示：设备类型、地区（ISO 代码 → 中文名）、语言、渠道 ----
  var displayNames = { desktop: i18n.device_desktop, mobile: i18n.device_mobile, tablet: i18n.device_tablet, Unknown: i18n.unknown };
  var channelNames = i18n.channels || {};
  var regionNames = null, langNames = null;
  try { regionNames = new Intl.DisplayNames(['zh-CN'], { type: 'region' }); } catch (e) { /* 老浏览器显示代码 */ }
  try { langNames = new Intl.DisplayNames(['zh-CN'], { type: 'language' }); } catch (e) { /* 同上 */ }
  function tr(s) { return displayNames[s] || s; }
  function trRegion(code) { if (!code || code === 'Unknown') return tr(code); try { return regionNames ? regionNames.of(code) : code; } catch (e) { return code; } }
  function trLang(code) { if (!code || code === 'Unknown') return tr(code); try { return langNames ? langNames.of(code) + '/' + code : code; } catch (e) { return code; } }
  function trChannel(name) { return channelNames[name] || name; }
  var days = i18n.days || ['日', '一', '二', '三', '四', '五', '六'];
  var panelModes = { pages: 'pv', refs: 'pv', env: 'pv', geo: 'pv' };

  var tzOffset = new Date().getTimezoneOffset();
  var effectiveRange = null, trimmed = false;
  var queryRange = { start: minTimestamp, end: maxTimestamp };

  function computeRange() {
    var raw = getRawRange(period), a = raw.start, b = raw.end;
    if ((a < minTimestamp && b < minTimestamp) || (a > nowTimestamp && b > nowTimestamp)) { trimmed = false; effectiveRange = null; return null; }
    var sel = trimTimestampRange(a, b, minTimestamp, nowTimestamp);
    trimmed = sel.trimmed;
    effectiveRange = intersectRange(sel, queryRange);
    return effectiveRange;
  }

  function api(metric, countMode, extraParams) {
    if (!effectiveRange || !effectiveRange.start || !effectiveRange.end) return Promise.resolve(null);
    var url = '/admin/api/stats?startTimestamp=' + encodeURIComponent(effectiveRange.start) + '&endTimestamp=' + encodeURIComponent(effectiveRange.end) +
      '&tzOffset=' + tzOffset + '&metric=' + metric + (jsOnly ? '&js=1' : '');
    if (countMode) url += '&countMode=' + countMode;
    if (extraParams) url += '&' + extraParams;
    return fetch(url).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
  }

  function esc(s) { return s ? String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;') : ''; }
  function fmtDuration(s) {
    if (!s || s < 1) return '0 秒';
    if (s < 60) return s + ' 秒';
    var m = Math.floor(s / 60), r = s % 60;
    return r ? m + ' 分 ' + r + ' 秒' : m + ' 分';
  }

  // ---- 指标卡片（访客卡片点进会话列表，浏览卡片点进页面流转） ----
  function renderMetrics(metrics) {
    $('ac-metrics').innerHTML = metrics.map(function (m) {
      var val = m.key === 'duration' ? fmtDuration(m.value) : m.key === 'bounce' ? m.value + '%' : m.value.toLocaleString('zh-CN');
      var good = m.invertColor ? m.change < 0 : m.change > 0, bad = m.invertColor ? m.change > 0 : m.change < 0;
      var cls = good ? 'ac-change-up' : bad ? 'ac-change-down' : '';
      var arrow = m.change > 0 ? '↑' : m.change < 0 ? '↓' : '';
      var clickable = (m.key === 'visitors' || m.key === 'pageviews') ? ' ac-clickable' : '';
      var tip = m.key === 'visitors' ? ' title="看' + esc(i18n.sessions_title) + '"' : m.key === 'pageviews' ? ' title="看' + esc(i18n.sankey_title) + '"' : '';
      return '<div class="ac-metric' + clickable + '"' + tip + ' data-key="' + m.key + '"><div class="ac-metric-label">' + esc(labels[m.key] || m.key) +
        '</div><div class="ac-metric-value">' + val + '</div><span class="ac-metric-change ' + cls + '" title="跟上一段同样长的时间比">' + arrow + Math.abs(m.change) + '%</span></div>';
    }).join('');
  }

  // 趋势图的横轴：后端给的是 UTC 的日期或小时，换成本地时间显示。
  function localLabel(utcKey) {
    if (!utcKey) return '';
    if (utcKey.length <= 10) { var d = new Date(utcKey + 'T00:00:00Z'); return (d.getMonth() + 1) + '/' + d.getDate(); }
    return new Date(utcKey + ':00:00Z').getHours() + ':00';
  }

  var chartGranularity = 'daily';
  function renderChart(data) {
    if (chartInstance) { chartInstance.destroy(); chartInstance = null; }
    if (!data || !data.length || typeof Chart === 'undefined') return;
    chartInstance = new Chart($('ac-chart').getContext('2d'), {
      type: chartGranularity === 'hourly' ? 'bar' : 'line',
      data: {
        labels: data.map(function (r) { return localLabel(r.t); }),
        datasets: [
          { label: 'UV', data: data.map(function (r) { return r.uv; }), borderColor: INK, backgroundColor: alpha(INK, 0.14), fill: true, tension: 0.3, borderWidth: 2, pointRadius: 0, pointHitRadius: 10 },
          { label: 'PV', data: data.map(function (r) { return r.pv; }), borderColor: MUTED, backgroundColor: alpha(MUTED, 0.1), fill: true, tension: 0.3, borderWidth: 2, pointRadius: 0, pointHitRadius: 10 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        plugins: { legend: { display: false }, tooltip: { mode: 'index', intersect: false } },
        scales: {
          x: { grid: { display: false }, ticks: { maxTicksLimit: 12, font: { size: 11 }, color: MUTED } },
          y: { beginAtZero: true, grid: { color: RULE }, ticks: { font: { size: 11 }, color: MUTED, precision: 0 } },
        },
      },
    });
    var tz = ''; try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone; } catch (e) { /* 不显示时区 */ }
    function dot(color) { return '<span style="width:.75rem;height:.75rem;border-radius:50%;background:' + color + ';display:inline-block"></span>'; }
    $('ac-legend').innerHTML = '<span>' + dot(INK) + ' UV</span><span>' + dot(MUTED) + ' PV</span>' +
      (tz ? '<span class="ac-muted">' + esc(i18n.timezone) + '：' + esc(tz) + '</span>' : '');
  }

  // ---- 面板里的列表，可展开的行点开看明细 ----
  var expandMap = { domains: 'domain_detail', channels: 'channel_detail', devices: 'device_models', locations: 'location_cities' };
  var noExpand = { channel_detail: ['Direct', 'Internal'], device_models: ['desktop'] };
  var panelTranslate = { locations: trRegion, languages: trLang, channels: trChannel };
  function getEnvExpand() {
    var r = document.querySelector('input[name="env-sub"]:checked');
    if (!r) return null;
    return r.value === 'browsers' ? 'browser_versions' : r.value === 'systems' ? 'system_versions' : null;
  }

  function renderList(el, items, labelKey, expandMetric, translateFn) {
    if (el._acHandler) { el.removeEventListener('click', el._acHandler); el._acHandler = null; }
    if (!items || !items.length) { el.innerHTML = '<div class="ac-empty">—</div>'; return; }
    el.innerHTML = items.map(function (r, i) {
      var pct = r.pct !== undefined ? r.pct + '%' : '';
      var canExpand = expandMetric && !(noExpand[expandMetric] && noExpand[expandMetric].indexOf(r[labelKey]) >= 0);
      var label = (translateFn || tr)(r[labelKey]) || i18n.direct_label;
      return '<div class="ac-row' + (canExpand ? ' ac-expandable' : '') + '" data-expand-name="' + esc(r[labelKey] || '') + '" data-expand-metric="' + (expandMetric || '') + '" data-idx="' + i + '">' +
        '<span class="ac-label">' + esc(label) + (canExpand ? ' <span class="ac-arrow">▶</span>' : '') + '</span>' +
        '<span class="ac-value">' + r.views + '</span><span class="ac-pct">' + pct + '</span></div>';
    }).join('');
    if (!expandMetric) return;
    var handler = function (e) {
      var row = e.target.closest('.ac-expandable');
      if (!row) return;
      var name = row.dataset.expandName, metric = row.dataset.expandMetric;
      if (noExpand[metric] && noExpand[metric].indexOf(name) >= 0) return;
      var existing = row.nextElementSibling;
      if (existing && existing.classList.contains('ac-sub')) { existing.remove(); row.querySelector('.ac-arrow').textContent = '▶'; return; }
      row.querySelector('.ac-arrow').textContent = '▼';
      var sub = document.createElement('div');
      sub.className = 'ac-sub';
      sub.innerHTML = '<div class="ac-row ac-muted">…</div>';
      row.after(sub);
      var extra = 'expandName=' + encodeURIComponent(name);
      if (metric === 'location_cities') { var g = document.querySelector('input[name="geo-sub"]:checked'); if (g) extra += '&subDimension=' + g.value; }
      api(metric, null, extra).then(function (d) {
        if (!d || !d.length) { sub.innerHTML = '<div class="ac-row ac-muted">—</div>'; return; }
        sub.innerHTML = d.map(function (r) {
          var html, tipAttr = '';
          if (r.city && r.isp) html = '<span title="' + esc(r.city_tip || '') + '">' + esc(r.city) + '</span> · <span title="' + esc(r.tip || '') + '">' + esc(r.isp) + '</span>';
          else { html = esc(r.name === 'Unknown' ? i18n.unknown : (r.name || '—')); if (r.tip) tipAttr = ' title="' + esc(r.tip) + '"'; }
          return '<div class="ac-row"><span class="ac-label"' + tipAttr + '>' + html + '</span><span class="ac-value">' + r.views + '</span><span class="ac-pct"></span></div>';
        }).join('');
      });
    };
    el.addEventListener('click', handler);
    el._acHandler = handler;
  }

  // ---- 周热力图：星期 × 小时，点的大小是访问量；窄屏竖着排 ----
  function attachTip(container, selector) {
    var tip = document.createElement('div');
    tip.className = 'ac-tip';
    tip.hidden = true;
    container.appendChild(tip);
    container.addEventListener('mouseover', function (e) {
      var c = e.target.closest(selector);
      if (!c || !c.dataset.tip) return;
      tip.textContent = c.dataset.tip;
      tip.hidden = false;
    });
    container.addEventListener('mouseout', function (e) { if (e.target.closest(selector)) tip.hidden = true; });
    container.addEventListener('mousemove', function (e) {
      var rect = container.getBoundingClientRect();
      tip.style.left = (e.clientX - rect.left + 12) + 'px';
      tip.style.top = (e.clientY - rect.top - 30) + 'px';
    });
  }
  function renderHeatmap(grid) {
    if (!grid || !grid.length) return;
    var max = 0;
    grid.forEach(function (row) { row.forEach(function (v) { if (v > max) max = v; }); });
    var el = $('ac-heatmap');
    var narrow = el.clientWidth < 500;
    function cell(d, h) {
      var v = grid[d][h], size = max > 0 && v > 0 ? Math.max(10, Math.round(v / max * 100)) : 0;
      var dot = size > 0 ? '<div class="ac-hm-dot" style="width:' + size + '%;height:' + size + '%"></div>' : '';
      return '<div class="ac-hm-cell" data-tip="周' + days[d] + ' ' + h + ':00 · ' + v + '">' + dot + '</div>';
    }
    var html, d, h;
    if (narrow) {
      html = '<div class="ac-hm-grid-v"><div></div>';
      for (d = 0; d < 7; d++) html += '<div class="ac-hm-hlabel">' + days[d] + '</div>';
      for (h = 0; h < 24; h++) {
        html += '<div class="ac-hm-dlabel">' + (h % 2 === 0 ? h + ':00' : '') + '</div>';
        for (d = 0; d < 7; d++) html += cell(d, h);
      }
    } else {
      html = '<div class="ac-hm-grid-h"><div></div>';
      for (h = 0; h < 24; h++) html += '<div class="ac-hm-hlabel">' + (h % 3 === 0 ? h : '') + '</div>';
      for (d = 0; d < 7; d++) {
        html += '<div class="ac-hm-dlabel">周' + days[d] + '</div>';
        for (h = 0; h < 24; h++) html += cell(d, h);
      }
    }
    el.innerHTML = html + '</div>';
    attachTip(el, '.ac-hm-cell');
  }

  // ---- 世界地图：按国家的访问量深浅着色，滚轮缩放、拖动平移、双击复原 ----
  // world-atlas 用 ISO 3166-1 数字代码，统计用两位字母代码，这张表对照（logflare 原样）。
  var isoNumToAlpha2 = {'004':'AF','008':'AL','012':'DZ','016':'AS','020':'AD','024':'AO','028':'AG','031':'AZ','032':'AR','036':'AU','040':'AT','044':'BS','048':'BH','050':'BD','051':'AM','056':'BE','060':'BM','064':'BT','068':'BO','070':'BA','072':'BW','076':'BR','084':'BZ','090':'SB','092':'VG','096':'BN','100':'BG','104':'MM','108':'BI','112':'BY','116':'KH','120':'CM','124':'CA','140':'CF','144':'LK','148':'TD','152':'CL','156':'CN','158':'TW','170':'CO','174':'KM','178':'CG','180':'CD','184':'CK','188':'CR','191':'HR','192':'CU','196':'CY','203':'CZ','204':'BJ','208':'DK','212':'DM','214':'DO','218':'EC','222':'SV','226':'GQ','231':'ET','232':'ER','233':'EE','234':'FO','242':'FJ','246':'FI','250':'FR','254':'GF','258':'PF','262':'DJ','266':'GA','268':'GE','270':'GM','275':'PS','276':'DE','288':'GH','292':'GI','296':'KI','300':'GR','304':'GL','308':'GD','312':'GP','316':'GU','320':'GT','324':'GN','328':'GY','332':'HT','340':'HN','344':'HK','348':'HU','352':'IS','356':'IN','360':'ID','364':'IR','368':'IQ','372':'IE','376':'IL','380':'IT','384':'CI','388':'JM','392':'JP','398':'KZ','400':'JO','404':'KE','408':'KP','410':'KR','414':'KW','417':'KG','418':'LA','422':'LB','426':'LS','428':'LV','430':'LR','434':'LY','438':'LI','440':'LT','442':'LU','446':'MO','450':'MG','454':'MW','458':'MY','462':'MV','466':'ML','470':'MT','478':'MR','480':'MU','484':'MX','492':'MC','496':'MN','498':'MD','499':'ME','504':'MA','508':'MZ','512':'OM','516':'NA','520':'NR','524':'NP','528':'NL','540':'NC','548':'VU','554':'NZ','558':'NI','562':'NE','566':'NG','570':'NU','578':'NO','583':'FM','585':'PW','586':'PK','591':'PA','598':'PG','600':'PY','604':'PE','608':'PH','616':'PL','620':'PT','624':'GW','626':'TL','630':'PR','634':'QA','642':'RO','643':'RU','646':'RW','659':'KN','662':'LC','670':'VC','674':'SM','678':'ST','682':'SA','686':'SN','688':'RS','690':'SC','694':'SL','702':'SG','703':'SK','704':'VN','705':'SI','706':'SO','710':'ZA','716':'ZW','720':'YE','724':'ES','728':'SS','729':'SD','740':'SR','748':'SZ','752':'SE','756':'CH','760':'SY','762':'TJ','764':'TH','768':'TG','776':'TO','780':'TT','784':'AE','788':'TN','792':'TR','795':'TM','798':'TV','800':'UG','804':'UA','807':'MK','818':'EG','826':'GB','831':'GG','832':'JE','833':'IM','834':'TZ','840':'US','854':'BF','858':'UY','860':'UZ','862':'VE','876':'WF','882':'WS','887':'YE','894':'ZM'};
  var mapData = null;
  function renderMap(items) {
    var el = $('ac-map');
    if (!items || !items.length) { el.innerHTML = '<div class="ac-empty">—</div>'; return; }
    var counts = {}, rows = {}, max = 0;
    items.forEach(function (r) { counts[r.name] = r.views; rows[r.name] = r; if (r.views > max) max = r.views; });
    function draw(topo) {
      var countries = topojson.feature(topo, topo.objects.countries);
      var w = el.clientWidth, h = Math.min(w * 0.55, 400);
      var path = d3.geoPath(d3.geoNaturalEarth1().fitSize([w, h], countries));
      var svg = '<svg viewBox="0 0 ' + w + ' ' + h + '" style="width:100%;height:auto">';
      countries.features.forEach(function (f) {
        var code = isoNumToAlpha2[f.id] || '', v = counts[code] || 0;
        var fill = v > 0 ? 'fill:currentColor;fill-opacity:' + Math.max(0.15, v / max).toFixed(3) : 'fill:var(--ink-soft)';
        var row = rows[code];
        var tip = code ? trRegion(code) + (row ? ' · UV ' + row.uv + ' / PV ' + row.pv : '') : '';
        svg += '<path d="' + path(f) + '" style="' + fill + ';stroke:var(--rule);stroke-width:.5;cursor:default" class="ac-map-country" data-tip="' + esc(tip) + '"></path>';
      });
      el.innerHTML = svg + '</svg>';
      attachTip(el, '.ac-map-country');
      var svgEl = el.querySelector('svg');
      var vb = { x: 0, y: 0, w: w, h: h }, dragging = false, from = { x: 0, y: 0 };
      function setVB() { svgEl.setAttribute('viewBox', vb.x + ' ' + vb.y + ' ' + vb.w + ' ' + vb.h); }
      svgEl.addEventListener('wheel', function (e) {
        e.preventDefault();
        var rect = svgEl.getBoundingClientRect();
        var mx = (e.clientX - rect.left) / rect.width * vb.w + vb.x, my = (e.clientY - rect.top) / rect.height * vb.h + vb.y;
        var nw = Math.min(w, Math.max(w / 8, vb.w * (e.deltaY > 0 ? 1.15 : 1 / 1.15))), nh = nw / w * h;
        vb.x = mx - (mx - vb.x) * nw / vb.w; vb.y = my - (my - vb.y) * nh / vb.h; vb.w = nw; vb.h = nh;
        setVB();
      }, { passive: false });
      svgEl.addEventListener('mousedown', function (e) { dragging = true; from = { x: e.clientX, y: e.clientY }; svgEl.style.cursor = 'grabbing'; });
      window.addEventListener('mousemove', function (e) {
        if (!dragging) return;
        var rect = svgEl.getBoundingClientRect();
        vb.x -= (e.clientX - from.x) / rect.width * vb.w; vb.y -= (e.clientY - from.y) / rect.height * vb.h;
        from = { x: e.clientX, y: e.clientY };
        setVB();
      });
      window.addEventListener('mouseup', function () { dragging = false; svgEl.style.cursor = ''; });
      svgEl.addEventListener('dblclick', function () { vb = { x: 0, y: 0, w: w, h: h }; setVB(); });
    }
    if (typeof topojson === 'undefined' || typeof d3 === 'undefined' || typeof d3.geoNaturalEarth1 === 'undefined') {
      el.innerHTML = '<div class="ac-empty">' + esc(i18n.map_loading) + '</div>';
      return;
    }
    if (mapData) { draw(mapData); return; }
    fetch('https://' + cdnHost + '/' + cfg.worldAtlas)
      .then(function (r) { return r.json(); })
      .then(function (topo) { mapData = topo; draw(topo); })
      .catch(function () { el.innerHTML = '<div class="ac-empty">' + esc(i18n.map_unavailable) + '</div>'; });
  }

  // ---- 各面板的加载 ----
  function setupTabs(containerId, targetId, panelId) {
    var container = $(containerId);
    container.addEventListener('click', function (e) {
      var btn = e.target.closest('.ac-tab');
      if (!btn) return;
      container.querySelectorAll('.ac-tab').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      var m = btn.dataset.metric;
      api(m, panelModes[panelId] || null).then(function (d) { renderList($(targetId), d, 'name', expandMap[m], panelTranslate[m]); });
    });
  }
  function loadPanel(panelId, metric, targetId, labelKey, expandMetric, translateFn) {
    api(metric, panelModes[panelId]).then(function (d) {
      renderList($(targetId), d, labelKey, expandMetric, translateFn);
      if (metric === 'locations' && !$('ac-map-view').hidden) renderMap(d);
    });
  }
  function loadEnvPanel() {
    var sub = document.querySelector('input[name="env-sub"]:checked');
    var activeTab = document.querySelector('#ac-env-tabs .ac-tab.active');
    var metric = activeTab ? activeTab.dataset.metric : 'env_system';
    if (metric === 'env_system') api(metric, panelModes.env, 'subDimension=' + (sub ? sub.value : 'systems')).then(function (d) { renderList($('ac-env'), d, 'name', getEnvExpand()); });
    else api(metric, panelModes.env).then(function (d) { renderList($('ac-env'), d, 'name', expandMap[metric]); });
  }
  function getPagesLabelKey() { var s = document.querySelector('input[name="pages-sub"]:checked'); return s && s.value === 'title' ? 'title' : 'path'; }
  function loadPagesPanel() {
    var metric = document.querySelector('#ac-pages-tabs .ac-tab.active').dataset.metric;
    api(metric, panelModes.pages).then(function (d) {
      var key = getPagesLabelKey();
      // 选了按标题看，没有标题（脚本没回报）的退回显示路径。
      if (d && key === 'title') d = d.map(function (r) { return Object.assign({}, r, { title: r.title || r.path }); });
      renderList($('ac-pages'), d, key);
    });
  }

  var activeView = 'default', sessionsPage = 1;
  function load() {
    var range = computeRange();
    show('ac-trimmed-hint', trimmed);
    if (!range) {
      show('ac-period-empty', true); show('ac-data-content', false); show('ac-sessions-view', false); show('ac-sankey-view', false);
      return;
    }
    show('ac-period-empty', false);
    show('ac-data-content', activeView === 'default');
    show('ac-sessions-view', activeView === 'sessions');
    show('ac-sankey-view', activeView === 'sankey');
    if (activeView === 'sessions') { loadSessions(sessionsPage); return; }
    if (activeView === 'sankey') { loadSankey(); return; }
    chartGranularity = timestampDiff(range.start, range.end) < 86400 ? 'hourly' : 'daily';
    api('overview').then(function (d) {
      if (!d) return;
      renderMetrics(d.metrics);
      if (d.granularity) chartGranularity = d.granularity;
      renderChart(d.chart);
    });
    loadPagesPanel();
    loadPanel('refs', document.querySelector('#ac-refs-tabs .ac-tab.active').dataset.metric, 'ac-refs', 'name',
      expandMap[document.querySelector('#ac-refs-tabs .ac-tab.active').dataset.metric], panelTranslate[document.querySelector('#ac-refs-tabs .ac-tab.active').dataset.metric]);
    loadEnvPanel();
    var geoMetric = document.querySelector('#ac-geo-tabs .ac-tab.active').dataset.metric;
    loadPanel('geo', geoMetric, 'ac-geo', 'name', expandMap[geoMetric], panelTranslate[geoMetric]);
    if (!$('ac-map-view').hidden) api('locations').then(renderMap);
    api('heatmap').then(function (d) { if (d) renderHeatmap(d); });
  }

  $('ac-pages-tabs').addEventListener('click', function (e) {
    var btn = e.target.closest('.ac-tab');
    if (!btn) return;
    this.querySelectorAll('.ac-tab').forEach(function (b) { b.classList.remove('active'); });
    btn.classList.add('active');
    loadPagesPanel();
  });
  document.querySelectorAll('input[name="pages-sub"]').forEach(function (r) { r.addEventListener('change', loadPagesPanel); });
  setupTabs('ac-refs-tabs', 'ac-refs', 'refs');

  // 技术面板：「系统」页签下才有子选项；系统 + 浏览器组合只按 PV 统计，不显示 UV/PV 切换。
  var envSubEl = $('ac-env-sub'), envModeToggle = document.querySelector('.ac-mode-toggle[data-panel="env"]');
  function updateEnvUI() {
    var activeTab = document.querySelector('#ac-env-tabs .ac-tab.active');
    var isSystem = activeTab && activeTab.dataset.metric === 'env_system';
    envSubEl.classList.toggle('visible', !!isSystem);
    var sub = document.querySelector('input[name="env-sub"]:checked');
    envModeToggle.hidden = !!(isSystem && sub && sub.value === 'os_browser');
  }
  updateEnvUI();
  $('ac-env-tabs').addEventListener('click', function (e) {
    var btn = e.target.closest('.ac-tab');
    if (!btn) return;
    this.querySelectorAll('.ac-tab').forEach(function (b) { b.classList.remove('active'); });
    btn.classList.add('active');
    updateEnvUI();
    loadEnvPanel();
  });
  document.querySelectorAll('input[name="env-sub"]').forEach(function (r) { r.addEventListener('change', function () { updateEnvUI(); loadEnvPanel(); }); });
  setupTabs('ac-geo-tabs', 'ac-geo', 'geo');

  // 地区面板：「地区」页签下才有城市 / 运营商子选项；城市 + 运营商组合只按 PV。换子选项时收起已展开的明细。
  var geoSubEl = $('ac-geo-sub'), geoModeToggle = document.querySelector('.ac-mode-toggle[data-panel="geo"]');
  function updateGeoUI() {
    var activeTab = document.querySelector('#ac-geo-tabs .ac-tab.active');
    var isLocations = activeTab && activeTab.dataset.metric === 'locations';
    geoSubEl.classList.toggle('visible', !!isLocations);
    var sub = document.querySelector('input[name="geo-sub"]:checked');
    geoModeToggle.hidden = !!(isLocations && sub && sub.value === 'both');
  }
  updateGeoUI();
  $('ac-geo-tabs').addEventListener('click', function () { setTimeout(updateGeoUI, 0); });
  document.querySelectorAll('input[name="geo-sub"]').forEach(function (r) {
    r.addEventListener('change', function () {
      updateGeoUI();
      document.querySelectorAll('#ac-geo .ac-sub').forEach(function (s) { s.remove(); });
      document.querySelectorAll('#ac-geo .ac-arrow').forEach(function (a) { a.textContent = '▶'; });
    });
  });

  // 趋势 / 世界地图切换
  document.querySelectorAll('input[name="chart-view"]').forEach(function (r) {
    r.addEventListener('change', function () {
      var isMap = r.value === 'map';
      show('ac-chart-view', !isMap);
      show('ac-map-view', isMap);
      if (isMap) api('locations').then(renderMap);
    });
  });

  // UV / PV 切换
  var panelReload = {
    pages: loadPagesPanel,
    refs: function () { var m = document.querySelector('#ac-refs-tabs .ac-tab.active').dataset.metric; loadPanel('refs', m, 'ac-refs', 'name', expandMap[m], panelTranslate[m]); },
    env: loadEnvPanel,
    geo: function () { var m = document.querySelector('#ac-geo-tabs .ac-tab.active').dataset.metric; loadPanel('geo', m, 'ac-geo', 'name', expandMap[m], panelTranslate[m]); },
  };
  document.querySelectorAll('.ac-mode-toggle').forEach(function (toggle) {
    toggle.addEventListener('click', function (e) {
      var btn = e.target.closest('.ac-mode');
      if (!btn) return;
      toggle.querySelectorAll('.ac-mode').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      panelModes[toggle.dataset.panel] = btn.dataset.mode;
      panelReload[toggle.dataset.panel]();
    });
  });

  $('ac-js-only').addEventListener('change', function () { jsOnly = this.checked; load(); });

  // ---- 时间范围：预设按钮、自定义日期、同一天时可选「截至某时的前 24 小时」 ----
  var customRangeEl = $('ac-custom-range'), dateStartEl = $('ac-date-start'), dateEndEl = $('ac-date-end');
  var opt24hEl = $('ac-24h-option'), check24hEl = $('ac-24h-check'), hour24hEl = $('ac-24h-hour'), range24hEl = $('ac-24h-range');
  var today = toLocalDateStr(new Date());
  var minDate = minTimestamp ? toLocalDateStr(new Date(minTimestamp)) : '';
  dateEndEl.value = today;
  dateStartEl.max = dateEndEl.max = today;
  if (minDate) dateStartEl.min = dateEndEl.min = minDate;
  var d7 = new Date(); d7.setDate(d7.getDate() - 6);
  var d7Str = toLocalDateStr(d7);
  dateStartEl.value = minDate && d7Str < minDate ? minDate : d7Str;

  document.querySelectorAll('.ac-period[data-period]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('.ac-period[data-period]').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      if (btn.dataset.period === 'custom') { customRangeEl.hidden = false; update24hVisibility(); return; }
      customRangeEl.hidden = true; opt24hEl.hidden = true;
      check24hEl.checked = false; hour24hEl.disabled = true;
      customStart = customEnd = null;
      period = btn.dataset.period;
      load();
    });
  });
  function fmtLocalDT(d) { return d.getFullYear() + '/' + (d.getMonth() + 1) + '/' + d.getDate() + ' ' + String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); }
  function update24hRange() {
    var date = dateStartEl.value;
    if (!date) { range24hEl.textContent = ''; return; }
    if (!check24hEl.checked) { range24hEl.textContent = fmtLocalDT(localMidnight(date)) + ' – ' + fmtLocalDT(localEndOfDay(date)); return; }
    var h = parseInt(hour24hEl.value, 10) || 1;
    range24hEl.textContent = fmtLocalDT(new Date(localMidnight(date).getTime() + h * 3600000 - 86400000)) + ' – ' +
      fmtLocalDT(new Date(localMidnight(date).getTime() + h * 3600000 - 1));
  }
  function update24hVisibility() {
    var same = !customRangeEl.hidden && dateStartEl.value && dateStartEl.value === dateEndEl.value;
    if (!same) { opt24hEl.hidden = true; check24hEl.checked = false; hour24hEl.disabled = true; return; }
    var selected = dateStartEl.value, minH = 0, maxH = 23, disable = false;
    if (minTimestamp) {
      var minLocal = new Date(minTimestamp);
      if (toLocalDateStr(minLocal) === selected) { minH = minLocal.getHours(); disable = minH >= 23; }
    }
    opt24hEl.hidden = false;
    check24hEl.disabled = disable;
    if (disable) { check24hEl.checked = false; hour24hEl.disabled = true; }
    if (toLocalDateStr(new Date()) === selected) maxH = new Date().getHours();
    if (minH < 1) minH = 1;
    if (maxH < minH) { opt24hEl.hidden = true; check24hEl.checked = false; hour24hEl.disabled = true; return; }
    var opts = '';
    for (var h = minH; h <= maxH; h++) opts += '<option value="' + h + '">' + String(h).padStart(2, '0') + ':00</option>';
    hour24hEl.innerHTML = opts;
    update24hRange();
  }
  dateStartEl.addEventListener('change', function () {
    if (dateEndEl.value && dateStartEl.value > dateEndEl.value) dateEndEl.value = dateStartEl.value;
    update24hVisibility();
  });
  dateEndEl.addEventListener('change', update24hVisibility);
  check24hEl.addEventListener('change', function () { hour24hEl.disabled = !check24hEl.checked; update24hRange(); });
  hour24hEl.addEventListener('change', update24hRange);
  $('ac-custom-apply').addEventListener('click', function () {
    var s = dateStartEl.value, e = dateEndEl.value;
    if (!s || !e || s > e) return;
    period = 'custom'; customStart = s; customEnd = e;
    load();
  });

  // ---- 会话列表、页面流转（从访客、浏览两张卡片点进去） ----
  function enterView(view) { activeView = view; if (view === 'sessions') sessionsPage = 1; load(); }
  function exitView() { activeView = 'default'; load(); }
  $('ac-metrics').addEventListener('click', function (e) {
    var card = e.target.closest('.ac-metric');
    if (!card) return;
    if (card.dataset.key === 'visitors') enterView('sessions');
    else if (card.dataset.key === 'pageviews') enterView('sankey');
  });
  $('ac-sessions-back').addEventListener('click', exitView);
  $('ac-sankey-back').addEventListener('click', exitView);

  function loadSessions(page) {
    sessionsPage = page;
    api('sessions', null, 'page=' + page).then(function (d) {
      if (!d) return;
      var el = $('ac-sessions-list');
      $('ac-sessions-title').textContent = i18n.sessions_title + '（' + (d.total || 0) + '）';
      var pager = $('ac-sessions-pager');
      if (!d.sessions || !d.sessions.length) { el.innerHTML = '<div class="ac-empty">' + esc(i18n.no_sessions) + '</div>'; pager.innerHTML = ''; return; }
      var unk = i18n.unknown;
      el.innerHTML = d.sessions.map(function (s) {
        var line1 = '<strong>' + new Date(s.first_seen).toLocaleString('zh-CN') + '</strong> · ' + (s.referrer ? esc(s.referrer) : esc(i18n.direct_visit)) +
          (s.duration > 0 ? ' · ' + fmtDuration(s.duration) : '');
        var loc = s.country ? trRegion(s.country) : unk;
        var city = s.city || unk;
        loc += ' · ' + (s.region ? esc(s.region) + '/' + esc(city) : esc(city));
        if (s.lat && s.lng) loc = '<span title="' + s.lat + ', ' + s.lng + '">' + loc + '</span>';
        var isp = s.as_org ? esc(s.as_org) : unk;
        if (s.asn) isp = '<span title="AS' + s.asn + '">' + isp + '</span>';
        var line2 = loc + ' · ' + isp + ' · ' + (s.timezone ? esc(s.timezone) : unk) + ' · ' + (s.language ? esc(trLang(s.language)) : unk);
        var dt = s.device_type ? tr(s.device_type) : unk;
        if (s.device_model) dt += '（' + esc(s.device_model) + '）';
        var line3 = dt + ' · ' + (s.os ? esc(s.os + (s.os_ver ? ' ' + s.os_ver : '')) : unk) + ' · ' + (s.browser ? esc(s.browser + (s.browser_ver ? ' ' + s.browser_ver : '')) : unk);
        var trail = (s.trail || []).map(function (p) { return p.title ? '<span title="' + esc(p.title) + '">' + esc(p.path) + '</span>' : esc(p.path); }).join(' → ');
        return '<div class="ac-session-card"><div class="ac-session-meta">' + line1 + '</div><div class="ac-session-meta">' + line2 + '</div>' +
          '<div class="ac-session-meta">' + line3 + '</div><div class="ac-session-trail"><strong>' + s.page_count + ' 页</strong> ' + trail + '</div></div>';
      }).join('');
      var totalPages = Math.ceil(d.total / d.pageSize);
      if (totalPages <= 1) { pager.innerHTML = ''; return; }
      pager.innerHTML = (page > 1 ? '<button type="button" class="ac-period" data-page="' + (page - 1) + '">' + esc(i18n.prev_page) + '</button>' : '') +
        '<span>' + page + ' / ' + totalPages + '</span>' +
        (page < totalPages ? '<button type="button" class="ac-period" data-page="' + (page + 1) + '">' + esc(i18n.next_page) + '</button>' : '');
      pager.querySelectorAll('button').forEach(function (btn) { btn.addEventListener('click', function () { loadSessions(parseInt(btn.dataset.page, 10)); }); });
    });
  }

  function loadSankey() {
    api('sankey').then(function (d) {
      var el = $('ac-sankey');
      if (!d || !d.links || !d.links.length) { el.innerHTML = '<div class="ac-empty">' + esc(i18n.no_flow) + '</div>'; return; }
      if (typeof d3 === 'undefined' || typeof d3.sankey === 'undefined') { el.innerHTML = '<div class="ac-empty">流转图的库没加载上</div>'; return; }
      var truncInfo = d.truncInfo || {};
      var nodeSet = {}, nodeList = [];
      d.links.forEach(function (l) {
        [l.from, l.to].forEach(function (id) { if (!nodeSet[id]) { nodeSet[id] = { id: id }; nodeList.push(nodeSet[id]); } });
      });
      var links = d.links.map(function (l) { return { source: nodeList.indexOf(nodeSet[l.from]), target: nodeList.indexOf(nodeSet[l.to]), value: l.flow }; });
      var w = el.clientWidth || 800, h = Math.max(400, nodeList.length * 30);
      var graph = d3.sankey().nodeWidth(16).nodePadding(12).extent([[1, 1], [w - 1, h - 6]])({
        nodes: nodeList.map(function (n) { return Object.assign({}, n); }),
        links: links.map(function (l) { return Object.assign({}, l); }),
      });
      var NS = 'http://www.w3.org/2000/svg';
      var svg = document.createElementNS(NS, 'svg');
      svg.setAttribute('width', w); svg.setAttribute('height', h); svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
      function stripStep(s) { if (s === '_exit' || s === '_trunc') return ''; var m = s.match(/^s([0-9]+):(.*)/); return m ? '第' + (+m[1] + 1) + '步 ' + m[2] : s; }
      graph.links.forEach(function (link) {
        var p = document.createElementNS(NS, 'path');
        var isExit = link.target.id === '_exit', isTrunc = link.target.id === '_trunc';
        p.setAttribute('d', d3.sankeyLinkHorizontal()(link));
        p.setAttribute('style', 'fill:none;stroke:' + ((isExit || isTrunc) ? 'var(--muted)' : 'currentColor') + ';stroke-opacity:' + ((isExit || isTrunc) ? 0.18 : 0.28) +
          ';stroke-width:' + Math.max(1, link.width) + (isTrunc ? ';stroke-dasharray:6 3' : ''));
        var title = document.createElementNS(NS, 'title');
        var src = stripStep(link.source.id);
        if (isExit) title.textContent = src + ' → 离开：' + link.value;
        else if (isTrunc) { var tails = truncInfo[link.source.id] || []; title.textContent = src + ' → …（超过 6 步）：' + link.value + (tails.length ? '\n' + tails.join('\n') : ''); }
        else title.textContent = src + ' → ' + stripStep(link.target.id) + '：' + link.value;
        p.appendChild(title);
        svg.appendChild(p);
      });
      graph.nodes.forEach(function (node) {
        var rect = document.createElementNS(NS, 'rect');
        var isEnd = node.id === '_exit' || node.id === '_trunc';
        rect.setAttribute('x', node.x0); rect.setAttribute('y', node.y0);
        rect.setAttribute('width', node.x1 - node.x0); rect.setAttribute('height', Math.max(1, node.y1 - node.y0));
        rect.setAttribute('rx', '3');
        rect.setAttribute('style', 'fill:' + (isEnd ? 'var(--muted);fill-opacity:.5' : 'currentColor;fill-opacity:.85'));
        svg.appendChild(rect);
        var nm = node.id.match(/^s([0-9]+):(.*)/);
        if (isEnd || !nm) return;
        var text = document.createElementNS(NS, 'text');
        var isLast = !node.sourceLinks || !node.sourceLinks.length;
        text.setAttribute('x', isLast ? node.x0 - 6 : node.x1 + 6);
        text.setAttribute('y', (node.y0 + node.y1) / 2);
        text.setAttribute('dy', '0.35em');
        text.setAttribute('text-anchor', isLast ? 'end' : 'start');
        text.setAttribute('font-size', '12');
        var ts = document.createElementNS(NS, 'tspan');
        ts.setAttribute('font-weight', '700');
        ts.textContent = (+nm[1] + 1) + ' ';
        text.appendChild(ts);
        text.appendChild(document.createTextNode(nm[2]));
        svg.appendChild(text);
      });
      el.innerHTML = '';
      el.appendChild(svg);
    });
  }

  if (!minTimestamp) { show('ac-empty', true); show('ac-content', false); }
  else { show('ac-empty', false); show('ac-content', true); load(); }
})();
