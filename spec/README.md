# influencial 联邦格式（草案 v0）

influencial（自建联邦产品）的数据格式：各站和中枢 `hub.example` 之间交换内容用它，中枢发到联邦宇宙的帖子也带着它。
基于 ActivityPub / ActivityStreams 2.0，扩展词表的命名空间是 **`https://w3id.org/influencial/ns#`**（前缀 `influencial`）。
这是草案，字段名和结构都还会改；中枢在 `https://hub.example/ns` 发布词表的 JSON-LD 上下文（正本是 `be/app/vocab.py` 的 `CONTEXT`），跟着草案改；
`https://w3id.org/influencial/ns` 还没登记，登记后跳到这里。
各接收端的行为是读它们的源码核过的。

## 1. 产品结构

产品就是四个模块（所有者 2026-12-15 定的），创作只在外部平台和自营平台（WordPress、MediaWiki、Piwigo……）上做，产品不带编辑器：

```
抓取 ──条目──→ 选取 ──输出──→ 渲染器：各站网页、中枢网页、App（以后）
                        └──→ 联邦渲染器（发射）：包成 ActivityPub 帖子 → 中枢 → 关注者、中继
```

- **抓取**：平台插件 + 账号，一个数据源只抓一遍，一套后台服务所有站。抓进来的是**条目**（第 4 节）。
- **选取**：每个站对每个平台先用黑名单或白名单圈出基础条目，再按**选取模板**（第 6 节）挑，产出**输出**（第 5 节）。浏览时现选（渲染），或浏览时、定时选（发射）。
- **渲染**：同一份输出交给不同的渲染器。**发射也是一种渲染**，目标格式恰好是 ActivityPub（第 7 节）。
  站内渲染直接吃输出，不套 ActivityPub 外壳；中枢收到帖子后取出里面的输出，交给跟各站同一套的网页渲染器，所以两边显示一致。
- 跟访客有关的东西不进输出：界面语言、时区、主题、CDN 主机由渲染器现场处理；「整条不给某地区看」在选取时过滤，「同一条给不同地区不同版本」在渲染时挑（第 4.3 节）。

## 2. 扩展原则

所有者定的：**不允许以非标准方式扩展**。具体是：

1. 只用 JSON-LD 1.1 的标准机制：我们的术语在 `@context` 里定义，**内联在每条消息里**，不引用外部 context 网址
   （Takahē 只认它内置的几份 context；帖子经中继转发时，验签会丢掉 context 里没定义的字段）。
2. 先用现成的词表，没有才自己定义：ActivityStreams 2.0；schema.org（写成 `http://schema.org#`，跟长毛象一致）；ForgeFed（代码仓库、提交，`https://forgefed.org/ns#`）；
   长毛象 `toot:` 里已被各家实现的几个（`blurhash`、`focalPoint`、`attributionDomains`、`discoverable`、`indexable`）。
3. 不加没有命名空间的字段，不用下划线开头的私有字段。所以**不发 Misskey 的 `_misskey_content`**，Misskey 照它的规则把 HTML 转成 MFM。
4. 不发明新的活动类型：只用 `Create`、`Update`、`Delete`、`Follow`、`Accept`、`Reject`、`Undo`、`Announce`。
5. 扩展只能增加信息，不改变基础字段的含义：不认识 `influencial:` 的软件照 AS2 规则忽略它，看到的仍是一条完整、正常的帖子。
6. nodeinfo 的 `protocols` 只写 `activitypub`（nodeinfo 2.0/2.1 里它是枚举值，不能自己加名字）；我们的格式版本和能力写在 `metadata` 里。
7. 任意结构的 JSON（选取模板）用 JSON-LD 1.1 的 `@json` 类型原样携带。各家验中继转来的签名时认不认 `@json` 待实测（第 10 节），不认就换成别的标准写法。

## 3. 身份

- **账号对应人，不对应站**。actor 都在中枢，类型 `Person`，地址由联邦层 incarnial 定：`https://hub.example/@{用户名}@hub.example/`，给人看的主页是 `https://hub.example/@{用户名}/`。
- **别名**：每个站可以手动指定一个用户名当中枢账号的别名，用户名不必相同（`alice@site.example`、`bob@other.example` → `alice@hub.example`）；
  **一个中枢账号在一个站上只能有 0 或 1 个别名**，一个别名只指向一个中枢账号。没登记的查不到。
- **WebFinger**：站点域名对 `acct:{别名}@{站}` 回 `subject: acct:{用户名}@hub.example`，`self` 指 actor；中枢对规范名照常回答。显示出来的账号名一律是规范名。
  已知限制：用户名跟规范名不同的别名，GoToSocial 搜不到（它要求 subject 的用户名跟搜的一样）。
- **发帖身份**是中枢账号或它在某站的别名；**作者**是条目上的平台用户（第 4 节）。中枢账号另有一张「名下平台账号」表，
  作者在表里就是自己的作品，不在就显示「由 {发帖身份} 推荐」。
- actor 上带：
  - `attributionDomains`：各站域名（长毛象据此给分享出去的站内链接显示作者，站内页面要带 `<meta name="fediverse:creator" content="@{用户名}@hub.example">`）；
  - `attachment` 里的 `PropertyValue`：各站的别名，链到别名主页（别名主页带 `rel="me"` 回链，长毛象会打验证勾）；
  - `webfinger`（FEP-2c59）：规范名。
- **别名主页** `https://{站}/@{别名}`：浏览器看到这个别名在这个站发过的帖子；ActivityPub 请求转到 actor。

## 4. 条目

抓取模块产出的一条内容。所有者掰出的结构是 目标、平台、选取逻辑、标题、实质内容；其中选取逻辑配在栏目上、结果记在输出上（第 5、6 节），条目本身另加 时间、标识、热度、分类、作者。

| 含义 | 字段 | 说明 |
|---|---|---|
| 标识 | `id` | `https://hub.example/items/{平台}/{原始号}`，永远不变，能取回（`application/activity+json`） |
| 类型 | `type` | ActivityStreams 类型，可加 schema.org 类型：`["Image", "schema:Photograph"]`、`"Video"`、`"Article"`、`"Note"`、`"Collection"`…… |
| 平台 | `influencial:platform` | 平台加内容类型的号，如 `zhihu.answer`、`piwigo.photo`、`piwigo.album`、`douban.review`、`github.repo`、`video.work` |
| 目标 | `url` | 具体地址：站内页面或跳转页 `/to/…`。生成和识别地址的模板、正则写在平台插件的定义里，不在每条条目上 |
| 时间 | `published` | 带时区的时刻；只有日期的（出版年份等）写在类型自有字段里 |
| 标题 | `name` | 可空（语录没有标题） |
| 实质内容 | `content`、`attachment`、类型自有字段 | 文字放 `content`（HTML）；图、视频、音频放 `attachment`；别的结构用 schema.org 的属性（`exifData`、`contentLocation`、`license`、`isPartOf`、`hasPart`……），没有的才用 `influencial:` |
| 作者 | `attributedTo` | 嵌入的 `Person`：`name`、`url`（平台上的主页）、`icon`、`influencial:platform` |
| 热度 | `influencial:heat` | 数。每个平台在配置里写公式，把平台数据算成热度（知乎：赞同 : 收藏 = 1 : 20） |
| 分类 | `influencial:category` | 字符串，分类池用（`book`、`movie`、`music`……） |
| 地区限制 | `influencial:region` | 只给哪些地区、不给哪些地区（ISO 3166 代码，大陆是 `CN`）；选取时过滤 |
| 地区版本 | `influencial:variant` | 见 4.3 |
| 最近几条 | `influencial:recent` | 有序列表，容器带它自己最新的几条预览（仓库最新的三笔提交是 ForgeFed 的 `Commit`：`hash`、`summary`（说明的第一行）、`committed`，加 `influencial:branch`） |

已经写成条目的平台（`be/app/items.py`）：`weibo.quote`、`zhihu.excerpt`（schema.org 的 `Quotation`，`isPartOf` 指回答）、`zhihu.answer`（热度是赞同、收藏加权）、
`douban.review`（`category` 是书影音，`itemReviewed` 是评的条目）、`wordpress.post`（`context` 是所在站点）、`mediawiki.page`、`wechat.article`、
`piwigo.photo`、`instagram.post`、`commons.file`、`video.work`（`variant` 是 B站、YouTube 两份）、`zhihu.zvideo`、`douban.work`（schema.org 的 `Book`，
`datePublished` 是出版年份，`featured` 是代表作品）、`github.repo`（ForgeFed 的 `Repository`）。图放在 `image`（AS2 的 Image；几档尺寸的 `url` 是一组 Link）。

### 4.1 内联和引用

条目在输出里有两种写法：

- **内联**：完整写出来。适合小东西（一条语录、一张照片）。
- **引用**：只写 `id`、`type`、`name`、`preview`（AS2 的 `preview`，放封面）和 `totalItems`（集合的大小）；要完整内容时渲染器凭 `id` 现取。
  相册、视频合集在帖子里一律用引用：**选了哪个在发帖时定，里面有什么在浏览时取**。

### 4.2 容器

推荐一个频道、专栏、播放列表时，条目就是这个容器本身（类型 `Collection` 或 `Organization`/`Person`），带它的资料和最新几条（`orderedItems`，内联几条预览），
**不把它的内容逐条拉进选取池**（所有者定的：订不订阅是看的人自己决定）。

### 4.3 地区版本（地理位置中立）

同一个作品在不同平台各有一份时，条目带 `influencial:variant` 列表，渲染器按访客所在地区挑。视频是第一个用到的（所有者 2026-12-15 说这是产品特色）：

```json
"influencial:variant": [
  { "influencial:platform": "bilibili", "url": "https://www.bilibili.com/video/BV1xx…", "influencial:preferRegion": ["CN"] },
  { "influencial:platform": "youtube",  "url": "https://www.youtube.com/watch?v=…",     "influencial:preferRegion": ["*"] }
]
```

规则照现有的 `pickVideo`：有对应地区的版本用它；只有一份时谁都看这一份，除非这份对该地区不可用（只在 YouTube 的不给大陆访客）。
发到联邦的帖子没有具体访客，链接写跳转页，点的时候再按地区去。

## 5. 输出

选取模块一次选取的结果，渲染器的输入。类型是 `influencial:Output`（同时是 AS2 的 `OrderedCollection`）：

| 字段 | 说明 |
|---|---|
| `type` | `["OrderedCollection", "influencial:Output"]` |
| `influencial:key` | 栏目在这个站上的号（`interests`），渲染器按它找到栏目 |
| `influencial:site` | 来自哪个站（站点地址） |
| `influencial:alias` | 发帖身份，`acct:` 地址（中枢账号或它在这个站的别名） |
| `influencial:section` | 栏目：`name`、`influencial:icon`（图标名） |
| `influencial:view` | 显示形态：`region`（区域，如「思想」）、`card`（卡片）、`feature`（单个代表作）、`list`（列表） |
| `influencial:selection` | `{ "template": …, "result": … }`，`@json`：用的模板（第 6 节）和这一次的结果（哪个池子、硬币正反、分位……，池子图标和展示统计读它） |
| `orderedItems` | 选中的条目，有顺序；内联或引用 |
| `content` | 推荐语（可选）：发帖身份说的话，挂在「发帖身份 + 条目」上 |
| `published` | 选取的时刻 |

## 6. 选取模板

配在栏目上，是一段 JSON，由三种零件拼成。v0 先把现有各栏的规则都写得出来，语法以后再收紧。

- **池子**（从哪些条目里挑）：`random`（全部或抽一批样本）、`time`（最近 N 天、某个半年窗口）、`heat`（热度前 N 名）、`picked`（后台勾选的）、`category`（按分类分开）。
- **权重**（池子里每条被挑中的机会）：`uniform`；或几个因子相乘——`heat`（按分位，封在上下限之间，0 分的可以不参与）、`time`（半衰期，可指定用发布时间还是收录时间，封下限）、`boost`（后台标记的乘系数）。
- **组合**：掷骰定池（`pick_pool`）、掷硬币选权重（`coin`）、不够就扩窗（`expand`）、几种模式切换（`modes`）、挑几条（`count`）、全部列出并排序（`all` + `sort`）。

```json
{ "pools": [{ "name": "random" }], "weight": "uniform" }
```

```json
{
  "pools": [
    { "name": "latest", "kind": "time", "within_days": 30 },
    { "name": "hot",    "kind": "heat", "top": 100, "window": "half_year" },
    { "name": "random", "kind": "random", "sample": 30 }
  ],
  "pick_pool": "uniform",
  "coin": {
    "tails": "uniform",
    "heads": { "factors": [{ "heat": { "by": "quantile", "clamp": [0.1, 0.9], "skip_zero": true } }] }
  },
  "expand": { "latest": { "days": 30 }, "hot": { "half_years": 1 }, "random": { "sample": 30 } }
}
```

```json
{
  "pools": [{ "name": "random", "kind": "random", "sample": 60 }],
  "weight": { "combine": "product", "factors": [
    { "heat": { "by": "quantile", "clamp": [0.1, 0.9] } },
    { "time": { "half_life_days": 365, "clamp": [0.2, 1] } }
  ] },
  "count": 3
}
```

第二个是现在知乎的规则（`fe/src/lib/backend.ts` 的 `latestPlan`/`hotPlan`/`randomPlan`/`weightedPick`），第三个是照片改用热度和时间加权的样子。

## 7. 帖子（发射）

联邦渲染器把一份输出包成 `Create{Note}`。Note 本身是写给长毛象、GoToSocial、Misskey、Takahē/NeoDB 看的退化版，完整内容在 `influencial:output` 里。

| 字段 | 写法 |
|---|---|
| `id`、`url` | `id` 是 `{actor 地址}posts/{号}/`，`url` 是 `{主页地址}posts/{号}/`（GoToSocial 要求两者同主机）；`url` 这一页就是中枢上的完整显示 |
| `attributedTo` | actor 地址，字符串 |
| `to` / `cc` | `to` 含 `https://www.w3.org/ns/activitystreams#Public`，`cc` 含关注者集合 |
| `published` | 发出的时刻。**旧内容不推送**（长毛象会把投递来的旧帖排到关注者首页最上面） |
| `name`、`summary` | **不写**（GoToSocial、Takahē 会把它们当内容警告折叠正文）；`summary` 只在真要内容警告时用 |
| `content` | 退化正文，见下 |
| `contentMap` | 只放一种语言，内容跟 `content` 一样 |
| `attachment` | 最多 4 个 |
| `tag` | 署名提及（`Mention`，href 是 actor）、话题（`Hashtag`） |
| `influencial:output` | 完整的输出（第 5 节），整块作为 JSON-LD 1.1 的 `@json` 值原样带：消息的 context 只定义 `influencial` 和 `influencial:output` 两项。词表并进消息 context 会跟别家的同名词撞（`featured` 长毛象系已经用了） |

排帖子和发送的代码是 `be/app/emit.py`（默认只打印，不发）。下面的规矩里，末尾署名、话题、`blurhash` 以外的视频附件（mp4）还没做，视频只放封面。

退化正文的规矩：

- 类型一律 `Note`（长毛象收到 Article/Page/Video 只显示标题和链接）。
- 标题写成第一段 `<p><strong>…</strong></p>`；推荐语在前，原作的标题、摘录、出处在后。
- 只用 `p br a strong em del blockquote pre code ul ol li`；不放 `img`、表格（四家都去掉）；标签之间不留换行和缩进（Misskey 会变成真换行）。
- 正文 ≤ 约 8000 字（Misskey 超过 8192 截断），更长的给摘录加「全文」链接；**整条活动 ≤ 50KB**（Takahē 收件箱上限），JSON 用 UTF-8 直出。
- 图放附件，`url` 写 https 字符串，带 `name`（替代文字）、`blurhash`、`width`、`height`，单张 ≤ 约 10MB、长边 ≤ 2048。相册超过 4 张放前 4 张加相册链接。
- 自有视频附 mp4（H.264 + AAC，**有音轨**，≤ 40MB，源站支持 Range），`icon` 放封面；B站、YouTube 的只放封面图加链接。
- 末尾是署名：`<a class="u-url mention" href="{actor 的 url}">@{别名}@{站}</a>`，同时在 `tag` 里放 `Mention`。不带 `rel="me"`（Misskey 会因此不当提及）。
- 发出前定稿：Misskey 收不到编辑。改动发 `Update`（`updated` 递增，`published` 不变），删除发 `Delete`，之后这个 `id` 回 410。

签名：HTTP 签名一律 draft-cavage + `rsa-sha256`（POST 签 `(request-target) host date digest`，带 `Digest`；GET 签 `(request-target) host date`）；
投给中继的另加 `RsaSignature2017` 内嵌签名。只投公开帖。

## 8. 中枢

- 收到带 `influencial:output` 的帖子，按完整方式渲染（跟各站同一套网页渲染器）；没有的当普通帖子显示。
- 条目 `id` 能取回；引用型条目浏览时现取。条目后来被删，帖子页显示已删除。
- 对外提供：actor、WebFinger（规范名和各站别名）、nodeinfo、帖子页、条目、别名主页、这份词表（`/ns`）。
- 中继：订阅后收到的东西马上回 202 丢掉（仅广播，跟长毛象的做法一样）。
- 关注、取消关注归发射模块（要知道发给谁）；联邦上的回复当成一种抓取源，抓进库，显示不显示由选取和渲染决定。

## 9. 示例

```json
{
  "@context": ["https://www.w3.org/ns/activitystreams", {
    "influencial": "https://w3id.org/influencial/ns#", "influencial:output": { "@id": "influencial:output", "@type": "@json" },
    "toot": "http://joinmastodon.org/ns#", "blurhash": "toot:blurhash"
  }],
  "id": "https://hub.example/@alice@hub.example/posts/8f3k2/",
  "type": "Note",
  "attributedTo": "https://hub.example/@alice@hub.example/",
  "url": "https://hub.example/@alice/posts/8f3k2/",
  "to": ["https://www.w3.org/ns/activitystreams#Public"],
  "cc": ["https://hub.example/@alice@hub.example/followers/"],
  "published": "2026-12-20T10:00:00Z",
  "content": "<p><strong>京都·鸭川</strong></p><p>……</p><p><a class=\"u-url mention\" href=\"https://hub.example/@alice/\">@alice@site.example</a></p>",
  "attachment": [{ "type": "Image", "mediaType": "image/jpeg", "url": "https://site.example/image/123", "name": "鸭川的傍晚", "width": 1024, "height": 683, "blurhash": "…" }],
  "tag": [{ "type": "Mention", "href": "https://hub.example/@alice@hub.example/", "name": "@alice@site.example" }],
  "influencial:output": {
    "type": ["OrderedCollection", "influencial:Output"],
    "site": "https://site.example",
    "alias": "acct:alice@site.example",
    "section": { "name": "影像", "icon_name": "photo" },
    "view": "card",
    "selection": { "template": { "pools": [{ "name": "random", "kind": "random", "sample": 60 }], "weight": "uniform" }, "result": { "pool": "random" } },
    "orderedItems": [{
      "id": "https://hub.example/items/piwigo.photo/123",
      "type": ["Image", "schema:Photograph"],
      "platform": "piwigo.photo",
      "name": "京都·鸭川",
      "url": "https://site.example/photo/123",
      "published": "2019-04-02T08:12:00+09:00",
      "heat": 412
    }],
    "published": "2026-12-20T10:00:00Z"
  }
}
```

相册用引用：

```json
{ "id": "https://hub.example/items/piwigo.album/42", "type": "Collection", "platform": "piwigo.album",
  "name": "京都 2019", "url": "https://site.example/album/42", "totalItems": 136,
  "preview": { "type": "Image", "url": "https://site.example/image/9876/m640" } }
```

## 10. 待实测

在测试站上（中枢的测试域名，加临时起的 GoToSocial、Misskey，和我们现有的 NeoDB）逐条核：

- `@json` 的 `influencial:output` 经中继转发后，长毛象、Misskey、Takahē 验 `RsaSignature2017` 能不能通过；
- 署名提及在四家的实际样子（长毛象、Misskey 已读源码确认会认，GoToSocial 看客户端，Takahē 没核）；
- 别名的 WebFinger 跳转在四家的搜索里能不能找到；
- 50KB 上限下，一条带 4 张图、长正文和输出的帖子实际多大；
- 视频附件在四家的播放情况。
