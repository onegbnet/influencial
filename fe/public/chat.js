// 对话框（components/Chat.astro）的交互：把右侧浮动菜单里的邮件链接换成「对话」、用它开合窗口；发消息、显示对话都经 /api/chat（见 lib/chat.ts）。
// 对话靠服务端发的 cookie 接上（只在 /api/chat 下、页面读不到），这个脚本不读写浏览器存储，也不记任何状态到页面以外。
// 打开时先问开始过对话没有：没开始过的先是一张表（名字、Email 可以不填，加第一条消息，start），开始过的直接显示对话（thread）。
// 顶栏的信封换成「发邮件」：同一张表、Email 变成必填，发完不进对话界面：按钮写「邮件已发送」、
// 60 秒后变回「发送邮件」（那一条仍在对话里，切回对话能看到）。
// 没验证过的邮箱（不分大小写）先验证：按钮是「验证发件地址」，点了寄链接、按钮变「已点击验证链接」；链接点过以后按它就把信发出去；
// 寄出过了 300 秒还没验证成功的，按它时在提示处另给「重新发送验证链接」。
// 对话开着时才去问有没有新回复：刚有动静的两分钟里每 4 秒问一次，之后每 15 秒；标签页切到后台、窗口收起就不问。
// 中文输入法选字时按回车不算发送；回车发送，Shift+回车换行。
const root = document.querySelector('[data-chat]');
const toggle = document.querySelector('[data-chat-open]');
if (root && toggle) {
  // 收起后焦点回到菜单按钮（「对话」那一项在合着的菜单里，聚不上）。
  const menuButton = toggle.closest('details').querySelector('summary');
  const panel = root.querySelector('.chat-panel');
  const close = root.querySelector('.chat-close');
  const start = root.querySelector('.chat-start');
  const startSubmit = start.querySelector('.chat-submit');
  const startError = start.querySelector('.chat-error');
  const emailInput = start.querySelector('[name="email"]');
  const switcher = root.querySelector('.chat-switch');
  const title = root.querySelector('.chat-title');
  const resend = start.querySelector('.chat-resend');
  const hint = start.querySelector('.chat-hint');
  const mailLabel = startSubmit.querySelector('[data-for-mail]');
  const message = start.querySelector('textarea');
  const thread = root.querySelector('.chat-thread');
  const log = thread.querySelector('.chat-log');
  const form = thread.querySelector('.chat-form');
  const input = form.querySelector('textarea');
  const send = form.querySelector('.chat-send');
  const error = thread.querySelector('.chat-error');
  const FAST = 4000;
  const SLOW = 15000;
  const FAST_FOR = 120000;
  // 两条之间隔得久（或者是第一条），上面标一下时间。
  const TIME_GAP = 600;
  // 邮件发出去后按钮停用多久；验证链接寄出多久后可以要求重寄。
  const SENT_FOR = 60000;
  const RESEND_AFTER = 300000;
  const fine = matchMedia('(pointer: fine)');
  let open = false;
  let mode = 'loading';
  // 正在用「发邮件」那张表（盖在 mode 上面，切回去对话还是原样）。
  let mailing = false;
  let sentUntil = 0;
  // 填着的这个邮箱：'ok' 可以直接发（或还没填完整）、'need' 要先验证；寄过验证链接的记在 linked（小写）。
  let address = 'ok';
  let linked = '';
  let linkedAt = 0;
  let checking = Promise.resolve();
  let checkTimer = 0;
  let checkSeq = 0;
  let timer = 0;
  let lastChange = 0;
  let shown = '';
  let sending = false;
  // 发一条就换一个号：发之前已经出门的那次「问新回复」回来时，结果里还没有刚发的这条，不拿它盖掉。
  let epoch = 0;
  const fmt = new Intl.DateTimeFormat(document.documentElement.lang, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });

  const nearBottom = () => log.scrollHeight - log.scrollTop - log.clientHeight < 48;
  const toBottom = () => { log.scrollTop = log.scrollHeight; };

  function item(cls, text) {
    const li = document.createElement('li');
    li.className = cls;
    li.textContent = text;
    return li;
  }

  function render(messages) {
    const key = JSON.stringify(messages.map((m) => [m.from, m.at, m.text]));
    if (key === shown) return false;
    const stick = !shown || nearBottom();
    const before = shown ? JSON.parse(shown).length : 0;
    shown = key;
    const rows = [];
    let prev = 0;
    for (const m of messages) {
      if (!prev || m.at - prev >= TIME_GAP) rows.push(item('chat-time', fmt.format(new Date(m.at * 1000))));
      rows.push(item(`chat-msg ${m.from === 'me' ? 'me' : 'owner'}`, m.text));
      prev = m.at;
    }
    log.replaceChildren(...rows);
    if (stick) toBottom();
    if (messages.length > before) lastChange = Date.now();
    return true;
  }

  // 有鼠标的设备上把光标放进该填的地方；手机上一点开就弹键盘太冲。
  function focusFirst() {
    if (!fine.matches) return;
    if (mailing || mode === 'start') start.querySelector('input').focus();
    else if (mode === 'thread') input.focus();
  }

  // 窗口里现在放哪一块。
  function show() {
    panel.dataset.mode = mailing ? 'mail' : mode;
    start.hidden = !mailing && mode !== 'start';
    thread.hidden = mailing || mode !== 'thread';
  }

  function setMode(m) {
    if (m === mode) return;
    mode = m;
    show();
    if (mailing) return;
    if (m === 'thread') toBottom();
    focusFirst();
  }

  // 「发邮件」那张表现在到哪一步：按钮写什么、能不能按、消息是不是必填（寄验证链接时还不用写）。
  function paintVerify() {
    const waiting = mailing && linked !== '' && emailInput.value.trim().toLowerCase() === linked;
    const need = mailing && !waiting && address === 'need';
    const justSent = mailing && Date.now() < sentUntil;
    mailLabel.textContent = justSent ? root.dataset.tMailSent : waiting ? root.dataset.tClicked : need ? root.dataset.tVerify : root.dataset.tSendMail;
    startSubmit.disabled = sending || justSent;
    message.required = !need;
    showError(hint, waiting && !justSent ? root.dataset.tVerifySent : '');
    if (!waiting) resend.hidden = true;
  }

  // 问服务端这个地址要不要验证、要寄链接就寄。成了回 {verified, sent}，没成回 {problem}。
  async function verify(email, send) {
    try {
      const r = await fetch('/api/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, send }),
      });
      const b = await r.json().catch(() => ({}));
      if (r.ok && typeof b.verified === 'boolean') return b;
      return { problem: reason(r.status, b) };
    } catch {
      return { problem: root.dataset.tFailed };
    }
  }

  // 邮箱填完整了就去问一下认不认得，按钮跟着换。问不到当认得：发的时候服务端还会拦。
  function check() {
    clearTimeout(checkTimer);
    const seq = ++checkSeq;
    const email = emailInput.value.trim();
    checking = (async () => {
      let state = 'ok';
      if (mailing && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
        const b = await verify(email, false);
        if (b.verified === false) state = 'need';
      }
      if (seq !== checkSeq) return;
      address = state;
      paintVerify();
    })();
  }

  function setMailing(v) {
    mailing = v;
    resend.hidden = true;
    showError(startError, '');
    emailInput.required = v;
    for (const el of start.querySelectorAll('[data-for-mail]')) el.hidden = !v;
    for (const el of start.querySelectorAll('[data-for-chat]')) el.hidden = v;
    title.textContent = v ? root.dataset.tMail : root.dataset.tTitle;
    const label = v ? root.dataset.tOpen : root.dataset.tMail;
    switcher.setAttribute('aria-label', label);
    switcher.title = label;
    address = 'ok';
    paintVerify();
    check();
    show();
  }

  function schedule() {
    clearTimeout(timer);
    if (!open || document.hidden || mode === 'start') return;
    timer = setTimeout(refresh, Date.now() - lastChange < FAST_FOR ? FAST : SLOW);
  }

  async function refresh() {
    clearTimeout(timer);
    const asked = epoch;
    try {
      const r = await fetch('/api/chat', { cache: 'no-store' });
      if (r.ok && !sending && asked === epoch) {
        const b = await r.json();
        if (Array.isArray(b.messages)) {
          if (b.started) {
            render(b.messages);
            setMode('thread');
          } else if (mode !== 'start') {
            // 没开始过，或者那段对话已经没了（站点库清过）：从填表开始。
            shown = '';
            log.replaceChildren();
            setMode('start');
          }
        }
      }
    } catch {
      // 网络断了：下一轮再问。
    }
    schedule();
  }

  function showError(el, text) {
    el.textContent = text;
    el.hidden = !text;
  }

  function grow() {
    input.style.height = 'auto';
    input.style.height = `${input.scrollHeight + 2}px`;
  }

  function setOpen(v) {
    open = v;
    panel.hidden = !v;
    toggle.setAttribute('aria-expanded', String(v));
    toggle.setAttribute('aria-label', v ? root.dataset.tClose : root.dataset.tOpen);
    toggle.title = v ? root.dataset.tClose : root.dataset.tOpen;
    if (v) {
      lastChange = Date.now();
      refresh();
      if (mode === 'thread') toBottom();
      focusFirst();
    } else {
      clearTimeout(timer);
    }
  }

  // 服务端没收的原因，写给访客看。
  function reason(status, b) {
    if (status === 429) return root.dataset.tTooFast;
    if (b.error === 'bad_message' && b.message) return root.dataset.zh !== undefined ? `${b.message}。` : root.dataset.tInvalid;
    return root.dataset.tFailed;
  }

  // 发一条：开始对话的那一条带上名字和 Email（填了的话）。成了回 null，没成回给访客看的原因。
  async function post(body) {
    try {
      const r = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, page: location.pathname + location.search }),
      });
      const b = await r.json().catch(() => ({}));
      if (r.ok && Array.isArray(b.messages)) {
        shown = '';
        render(b.messages);
        lastChange = Date.now();
        return null;
      }
      // 地址要先验证（比如刚才没问到）：按钮换成「验证发件地址」。
      if (b.error === 'unverified') {
        address = 'need';
        paintVerify();
        return '';
      }
      return reason(r.status, b);
    } catch {
      // 网络断了：按没发出去算。
    }
    return root.dataset.tFailed;
  }

  function busy(v) {
    sending = v;
    switcher.disabled = v;
    resend.disabled = v;
    emailInput.readOnly = v;
    paintVerify();
  }

  // 寄了一条验证链接（第一次或重寄）。
  function linkSent(email) {
    linked = email.toLowerCase();
    linkedAt = Date.now();
    resend.hidden = true;
    paintVerify();
  }

  async function sendAgain() {
    if (sending) return;
    const email = emailInput.value.trim();
    busy(true);
    showError(startError, '');
    const b = await verify(email, true);
    busy(false);
    if (b.problem) {
      showError(startError, b.problem);
    } else if (b.sent) {
      linkSent(email);
    } else {
      // 这时候已经验证过了：按钮回到「发送邮件」。
      address = 'ok';
      linked = '';
      paintVerify();
    }
  }

  // 「发邮件」按下去：要验证的先寄链接；寄过的看点了没有。回 true 是可以发了。
  async function verified() {
    await checking;
    const email = emailInput.value.trim();
    const waiting = linked !== '' && email.toLowerCase() === linked;
    if (!waiting && address !== 'need') return true;
    const b = await verify(email, !waiting);
    if (b.problem) {
      showError(startError, b.problem);
    } else if (b.verified) {
      address = 'ok';
      linked = '';
      paintVerify();
      // 刚发现验证过了、消息还空着：留在表上让访客写。
      return message.value.trim() !== '';
    } else if (b.sent) {
      linkSent(email);
    } else {
      showError(startError, root.dataset.tVerifyPending);
      resend.hidden = Date.now() - linkedAt < RESEND_AFTER;
    }
    return false;
  }

  async function begin() {
    if (sending || (mailing && Date.now() < sentUntil)) return;
    const field = (name) => start.querySelector(`[name="${name}"]`).value;
    busy(true);
    epoch += 1;
    showError(startError, '');
    if (mailing && !(await verified())) {
      busy(false);
      schedule();
      return;
    }
    const problem = await post({ mail: mailing, name: field('name'), email: field('email'), text: field('text') });
    busy(false);
    if (problem !== null) {
      showError(startError, problem);
      return;
    }
    if (mailing) {
      // 名字和 Email 留着，只清掉消息；按钮停用一会儿。
      message.value = '';
      address = 'ok';
      linked = '';
      sentUntil = Date.now() + SENT_FOR;
      setTimeout(paintVerify, SENT_FOR);
      paintVerify();
    } else {
      start.reset();
    }
    setMode('thread');
    schedule();
  }

  async function submit() {
    const text = input.value.trim();
    if (!text || sending) return;
    sending = true;
    epoch += 1;
    send.disabled = true;
    showError(error, '');
    const pending = item('chat-msg me pending', text);
    log.append(pending);
    toBottom();
    input.value = '';
    grow();
    const problem = await post({ text });
    pending.remove();
    if (problem !== null) {
      // 没发出去：字放回输入框，不用重打。
      if (!input.value) input.value = text;
      grow();
      showError(error, problem);
    }
    sending = false;
    send.disabled = false;
    schedule();
  }

  toggle.addEventListener('click', (e) => {
    e.preventDefault();
    setOpen(!open);
  });
  // 当按钮用的链接，空格键也要能按。
  toggle.addEventListener('keydown', (e) => {
    if (e.key === ' ') {
      e.preventDefault();
      toggle.click();
    }
  });
  switcher.addEventListener('click', () => {
    setMailing(!mailing);
    if (!mailing && mode === 'thread') toBottom();
    focusFirst();
  });
  close.addEventListener('click', () => {
    setOpen(false);
    menuButton.focus();
  });
  emailInput.addEventListener('input', () => {
    if (!mailing) return;
    clearTimeout(checkTimer);
    address = 'ok';
    showError(startError, '');
    paintVerify();
    checkTimer = setTimeout(check, 500);
  });
  emailInput.addEventListener('change', () => {
    if (mailing) check();
  });
  resend.addEventListener('click', sendAgain);
  start.addEventListener('submit', (e) => {
    e.preventDefault();
    begin();
  });
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    submit();
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      submit();
    }
  });
  input.addEventListener('input', grow);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && open) {
      setOpen(false);
      menuButton.focus();
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (open && !document.hidden) refresh();
    else clearTimeout(timer);
  });
  root.hidden = false;
  toggle.setAttribute('role', 'button');
  toggle.setAttribute('aria-controls', 'chat-panel');
  setOpen(false);
}
