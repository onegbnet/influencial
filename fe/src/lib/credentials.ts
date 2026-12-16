import instance from './instance.ts';
// 抓取（和对话框的 Telegram 机器人）用到的凭据：每样是什么、哪些任务用、怎么拿到、怎么填。后台仪表盘「凭据」一节照这份显示，所有者记不住取法，失效时照着做。
// 凭据由抓取进程自己存、自己续（所有者 2026-11-04 定的，不经运维）：值在后台粘贴、B站扫码登录，都经 ognb 转给抓取进程（be/app/creds.py）。
// id 跟 be/app/creds.py 的编号一样。文字里 `…` 显示成代码，网址显示成链接（见 credentialText）。

export interface Credential {
  id: string;
  label: string;
  /** 抓取进程里的名字（给维护的人对照 be/app/creds.py，页面上不显示） */
  key: string;
  /** 怎么填：粘贴一个值，还是扫码登录（扫码才拿得到续期令牌，登录状态由程序自己续） */
  kind: 'paste' | 'qr';
  /** 用它的抓取任务（be/app 里的任务名） */
  jobs: string[];
  /** 填好以后还要再做一步的页面（Telegram 机器人要绑定所有者的帐号） */
  bind?: { href: string; label: string };
  /** 会不会过期、什么时候过期 */
  lifetime: string;
  steps: string[];
  notes: string[];
}

// 从浏览器里取 cookie 的通用提示：步骤按 Chrome / Edge 写，别的浏览器入口不一样。
const COOKIE_OTHER_BROWSERS = 'Firefox：F12 →「存储」→ Cookie。Safari：先在设置里打开「开发」菜单，再用「网页检查器」→「存储」→ Cookie。';
const COOKIE_KEEP_LOGGED_IN = '复制完直接关掉标签页，别点「退出登录」：从浏览器复制的 cookie 跟浏览器里那次登录是同一个，在那个浏览器里退出或者改密码，它会立刻失效。';

export const CREDENTIALS: Credential[] = [
  {
    id: 'zhihu-secret',
    label: '知乎 Access Secret',
    key: 'ZHIHU_ACCESS_SECRET',
    kind: 'paste',
    jobs: ['zhihu'],
    lifetime: '官方没写有效期。',
    steps: [
      '在电脑浏览器打开 https://developer.zhihu.com/profile ，用你的知乎账号登录。',
      '点「申请新 Access Secret」，把生成的那串复制下来。',
    ],
    notes: ['它等于你在知乎开放平台上的身份，只填在这里，别贴在聊天里。'],
  },
  {
    id: 'zhihu-cookie',
    label: '知乎网页登录 cookie（z_c0）',
    key: 'ZHIHU_Z_C0',
    kind: 'paste',
    jobs: ['zhihu_video', 'zhihu_login'],
    lifetime: '到期日看 cookie 那一行的「过期时间 / Expires」；退出登录、改密码会提前失效。填好以后程序每天带着它打开一次知乎，知乎发了新的就换上（任务「知乎登录保活」的状态里写着这次换没换）。',
    steps: [
      '在电脑浏览器（Chrome 或 Edge）打开 https://www.zhihu.com ，登录你的账号。',
      '按 F12 打开开发者工具，顶上选「应用 / Application」，左边展开「Cookie」，点 `https://www.zhihu.com`。',
      '在表格上方的筛选框里输入 `z_c0`，挑「域 / Domain」是 `.zhihu.com` 的那一行，把「值」整串复制下来。它以 `2|1:0|` 开头，中间有竖线和冒号，原样复制，不要改。',
    ],
    notes: [COOKIE_KEEP_LOGGED_IN, '它等于你知乎账号的登录状态，只填在这里，别贴在聊天里。', COOKIE_OTHER_BROWSERS],
  },
  {
    id: 'bilibili-cookie',
    label: 'B站登录 cookie（SESSDATA）',
    key: 'BILIBILI_SESSDATA',
    kind: 'qr',
    jobs: ['bilibili', 'bilibili_login'],
    lifetime: '扫码登录以后由程序自己续期（每 12 小时问一次 B站要不要续），不用再管；改了 B站密码会让它失效，到时候再扫一次。',
    steps: [
      '点下面的「扫码登录」，页面上会出一个二维码。',
      '打开手机上的哔哩哔哩 App，用「扫一扫」扫这个二维码，在 App 里确认登录。',
      '页面显示登录好了就完事。',
    ],
    notes: [
      '这是程序自己的一次登录，跟你浏览器里那次互不相干：你在浏览器里退出登录、换电脑都不影响它。',
      '登录是从新加坡的服务器发起的，App 上要是问是不是本人在新设备上登录，确认就行。',
    ],
  },
  {
    id: 'douban-cookie',
    label: '豆瓣网页登录 cookie（dbcl2）',
    key: 'DOUBAN_DBCL2',
    kind: 'paste',
    jobs: ['douban', 'douban_login'],
    lifetime: '登录后一个月到期（看 cookie 那一行的「过期时间 / Expires」）；退出登录、改密码会提前失效。填好以后程序每天带着它打开一次豆瓣，豆瓣发了新的就换上，快到期还没换就在这里提醒你重新填（任务「豆瓣登录保活」的状态里写着这次换没换、哪天到期）。没有它，作品栏只能凑豆瓣不登录给的几份「前 10」，作品多于 10 部就会缺。',
    steps: [
      '在电脑浏览器（Chrome 或 Edge）打开 https://www.douban.com ，登录你的账号。',
      '按 F12 打开开发者工具，顶上选「应用 / Application」，左边展开「Cookie」，点 `https://www.douban.com`。',
      '在表格上方的筛选框里输入 `dbcl2`，把那一行的「值」整串复制下来。它是一对双引号括着的「一串数字:一串字母数字」，带不带引号都行。',
    ],
    notes: [COOKIE_KEEP_LOGGED_IN, '它等于你豆瓣账号的登录状态，只填在这里，别贴在聊天里。', COOKIE_OTHER_BROWSERS],
  },
  {
    id: 'flickr-key',
    label: 'Flickr API key',
    key: 'FLICKR_API_KEY',
    kind: 'paste',
    jobs: ['flickr', 'flickr_details'],
    lifetime: '不会自己过期；在 Flickr 上删了应用或停用了 key 才失效。',
    steps: [
      '登录 Flickr，打开 https://www.flickr.com/services/apps/by/me ，这里列着你建过的应用。',
      '点进 ogn 用的那个应用，页面上的 Key 就是（Secret 现在用不上，不用填）。',
      '列表是空的或者应用删了，就申请一个新的非商业用途的 key：Flickr 现在只给 Pro 会员申请。',
    ],
    notes: [],
  },
  {
    id: 'youtube-key',
    label: 'YouTube API key',
    key: 'YOUTUBE_API_KEY',
    kind: 'paste',
    jobs: ['youtube'],
    lifetime: '不会自己过期；在 Google Cloud 上删了或改了限制才失效。每天 1 万点免费额度，一天一轮只用几十点，不用绑信用卡。',
    steps: [
      '打开 https://console.cloud.google.com/apis/credentials ，用建 key 的那个 Google 账号登录，顶上的项目选择器切到当时建的项目。',
      '「API 密钥」下面那一行就是，点「显示密钥」复制。',
      '没有了就新建：先在「API 和服务」→「库」里搜 YouTube Data API v3 点「启用」，再回「凭据」→「创建凭据」→「API 密钥」；建好后编辑它，「API 限制」选「限制密钥」只勾 YouTube Data API v3，「应用限制」选「无」（调用它的是服务器）。',
    ],
    notes: [],
  },
  {
    id: 'instagram-token',
    label: 'Instagram 令牌',
    key: 'INSTAGRAM_ACCESS_TOKEN',
    kind: 'paste',
    jobs: ['instagram', 'instagram_login'],
    lifetime: '看是哪种令牌。「Instagram 登录」的令牌（IGAA 开头）60 天到期，填好以后程序每天刷新一次、每次再给 60 天，到期日在任务「Instagram 登录保活」的状态里；过了期就刷新不了，要重新生成。Meta 商务后台系统用户的令牌（EAA 开头）程序不能刷新，到期日看你生成时选的有效期（60 天或永不过期），到期前这里不会提醒，失效了任务会报「凭证失效」。',
    steps: [
      '要的是创作者或商家（专业）账号：Instagram App → 设置 → 账号类型和工具 → 切换为专业账号。',
      '做法一，Meta 商务后台的系统用户令牌：打开 https://business.facebook.com/settings ，「用户」→「系统用户」里选（或添加）一个系统用户，「添加资产」把你的 Instagram 账号分配给它（至少「查看」），再点「生成令牌」，选你的应用、有效期（选「永不过期」就不用再管）、权限勾 `instagram_basic`，把生成的那一长串（EAA 开头）复制下来填在这里。',
      '做法二，Instagram 登录的令牌：打开 https://developers.facebook.com/apps/ ，进你的应用，左边菜单「Instagram」→「使用 Instagram 登录的 API 设置」，在「生成访问口令 / Generate access tokens」里添加账号、点「Generate token」，复制出来的（IGAA 开头）填在这里。',
    ],
    notes: ['自己的账号用标准权限，不用提交应用审核。令牌等于你 Instagram 账号的读取权限，只填在这里，别贴在聊天里，也别经别人转。'],
  },
  {
    id: 'wechat-appid',
    label: '微信公众号 AppID',
    key: 'WECHAT_APPID',
    kind: 'paste',
    jobs: ['wechat'],
    lifetime: '不会自己过期。',
    steps: [
      '用管理员微信扫码登录 https://mp.weixin.qq.com/ 。',
      '左侧菜单最下面「设置与开发」→「开发接口管理」→「基本配置」，「公众号开发信息」里的「开发者ID（AppID）」就是，以 wx 开头，直接复制。',
    ],
    notes: ['接口还要求把 ognb 的出口 IP 加进同一页的「IP白名单」；没加或者 IP 变了，这一项的状态会报「凭证失效」并写明这件事。'],
  },
  {
    id: 'wechat-secret',
    label: '微信公众号 AppSecret',
    key: 'WECHAT_APPSECRET',
    kind: 'paste',
    jobs: ['wechat'],
    lifetime: '不会自己过期；在公众号后台重置 Secret 以后旧的立刻失效。',
    steps: [
      '同上，「基本配置」里的「开发者密码（AppSecret）」，默认不显示，点「重置」或「启用」，管理员再扫一次码，才会显示。',
      '只显示这一次，关掉页面就看不到了，马上复制填在这里；只能重置、没法再看。',
    ],
    notes: ['重置会让旧 Secret 立刻失效：先确认没有别的东西（微信插件、排版工具、第三方服务）在用它。它等于你公众号的接口权限，只填在这里，别贴在聊天里。'],
  },
  {
    id: 'telegram-token',
    label: 'Telegram 机器人令牌（对话框）',
    key: 'TELEGRAM_BOT_TOKEN',
    kind: 'paste',
    jobs: ['telegram'],
    bind: { href: '/admin/login/telegram', label: '绑定' },
    lifetime: '不会自己过期；在 @BotFather 里对这个机器人发 /revoke 才会换新的，旧的立刻失效。',
    steps: [
      '在 Telegram 里搜 `@BotFather`（名字旁边有蓝色认证标记的那个），点开，按「开始 / Start」。',
      `发 \`/newbot\`，按它的提示先给机器人起个名字（显示用，比如「${instance.domain} 对话」），再起个用户名（要以 \`bot\` 结尾，比如 \`mysite_bot\`）。`,
      '它回的那条消息里，`Use this token to access the HTTP API:` 下面那一串（数字、冒号、再一长串字母数字）就是令牌，整串复制下来填在这里。',
      '保存以后点下面的「绑定」，在 Telegram 里打开机器人按「开始 / Start」，机器人回「绑定好了」就完事：从那以后网站右下角会出现对话按钮。',
    ],
    notes: [
      '访客在网站对话框里发的消息会转到你的 Telegram；你对着那条消息「回复」（长按或右滑那条消息），回复就出现在访客的对话框里。不对着回复的，机器人会提醒你。',
      '这个令牌只给对话框用：别再拿它接别的程序或 webhook，同一个机器人只能有一处在收消息。',
      '令牌等于这个机器人的全部权限，只填在这里，别贴在聊天里。',
    ],
  },
  {
    id: 'mailgun-key',
    label: `Mailgun 钥匙（回 ${instance.email} 的邮件）`,
    key: 'MAILGUN_API_KEY',
    kind: 'paste',
    jobs: [],
    lifetime: '不会自己过期；在 Mailgun 后台删掉或换掉才失效。',
    steps: [
      `手里已经有 ${instance.domain} 这个域发信用的钥匙的话，直接粘贴在这里。`,
      `没有就登录 Mailgun 后台，在 ${instance.domain} 这个域的设置里找发信用的钥匙（Sending API keys），新建一把，复制下来填在这里（一般只显示这一次）。`,
    ],
    notes: [
      `发到 ${instance.email} 的信会转到你的 Telegram；你对着那条「回复」，就以 ${instance.email} 回一封邮件，用的就是这把钥匙。`,
      '这把钥匙别的程序也在用的话，换了要一起换。',
    ],
  },
];

// 填了新的以后：抓取进程马上叫醒用它的任务（下一轮 30 秒内就跑），不用等重试时间。
export const PICKUP_NOTE = '保存或扫码登录以后，用它的任务半分钟内就会重跑一轮，这一条的状态几分钟内更新。';

const BAD_STATES = ['auth_invalid', 'no_secret', 'need_login'];

/** 一样凭据现在的状态：用它的任务里有一个报了要所有者处理的状态，就是那个状态；任务全停了是 off；都没跑过返回 null。 */
export function credentialState(c: Credential, jobs: Record<string, { state: string }>): string | null {
  const states = c.jobs.map((j) => jobs[j]?.state).filter((s): s is string => !!s);
  if (!states.length) return null;
  if (states.every((s) => s === 'off')) return 'off';
  return BAD_STATES.find((s) => states.includes(s)) ?? 'ok';
}

export const isBadState = (s: string | null) => !!s && BAD_STATES.includes(s);

const escapeHtml = (s: string) => s.replace(/[&<>"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[ch]!);

/** 把上面写的文字变成 HTML：`…` 成代码，网址成新窗口打开的链接（只有这份文件里写死的文字会进来）。 */
export function credentialText(s: string): string {
  return s.split('`').map((part, i) => {
    const t = escapeHtml(part);
    if (i % 2) return `<code>${t}</code>`;
    return t.replace(/https?:\/\/[^\s，。（）]+/g, (u) => `<a href="${u}" target="_blank" rel="noopener noreferrer">${u}</a>`);
  }).join('');
}
