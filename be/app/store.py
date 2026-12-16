"""存储：托管的 PostgreSQL，两类库。

- 数据源库：抓来的内容（知乎、微博、豆瓣）、抓取任务的调度和状态。只有抓取进程（main.py）写它，接口进程（serve.py）只读。
- 站点库：每个站点（正式站、预览站）自己的访问统计和后台设置，只有接口进程读写。所有者定的：测试和生产各有各的库，
  站点库之间、站点库和数据源库之间都不同步，预览站的库可以随便造假、删改；它们从同一个数据源取内容。
  要用假数据源，就造一个表结构一样的库、把数据源句柄指过去。

数据源库的连接参数从凭证文件里的 PGHOST / PGPORT / PGDATABASE / PGUSER / PGPASSWORD 读（运维 放进来的句柄），
文件里没有的项交给 libpq 按它自己的规矩找（PG* 环境变量），本地测试就是这样连测试库的。
站点库的是同名加前缀的那一套（SITES），主机、端口没单独给就跟数据源库一样（同一个托管实例）。
时间一律存 Unix 秒（bigint），对外给 ISO 时间由 API 负责转。
"""

import re
import json
import os

import psycopg
from psycopg.rows import dict_row

from common import instance_setting, load_secrets, now

KV = """
CREATE TABLE IF NOT EXISTS kv (
  key   text PRIMARY KEY,
  value text NOT NULL
);
"""

# 数据源库：kv 里放抓取任务的调度时间、额度计数、导入文件的指纹、各任务的状态（status:<任务>，JSON）。
SCHEMA = KV + """
-- 知乎本人创作。id 是 "<类型>:<链接最后一段>"，链接的写法变了 id 也不变。
-- 列表接口给标题、摘要和计数，全文另取。
-- last_seen_at 早于 kv 里 zhihu:last_full_list_at 的条目，说明已经从知乎上删掉或设为不公开。
CREATE TABLE IF NOT EXISTS zhihu_contents (
  id              text PRIMARY KEY,
  url             text NOT NULL UNIQUE,
  content_type    text NOT NULL,
  title           text NOT NULL,
  summary         text NOT NULL,
  created_at      bigint NOT NULL,
  like_count      bigint NOT NULL,
  comment_count   bigint NOT NULL,
  favorite_count  bigint NOT NULL,
  first_seen_at   bigint NOT NULL,
  last_seen_at    bigint NOT NULL,
  body            text,
  body_fetched_at bigint,
  body_error      text
);
CREATE INDEX IF NOT EXISTS zhihu_contents_created ON zhihu_contents (created_at DESC, id DESC);

-- 微博：所有者 Cloudflare KV「weibo」命名空间的一次性导出（静态，已不再更新），由 weibo_import.py 导入。
-- 三个计数在 KV 里叫 ccount / fcount / vcount，按微博的惯例理解成评论、转发、点赞；原始 value 存在 raw 里，
-- 含义以后要改还能回查。is_quote：在 KV 的 quotes 列表里（所有者挑出的语录）。正文是 m.weibo.cn 的 HTML。
CREATE TABLE IF NOT EXISTS weibo_posts (
  id            text PRIMARY KEY,
  text          text NOT NULL,
  created_at    bigint NOT NULL,
  comment_count bigint NOT NULL,
  repost_count  bigint NOT NULL,
  like_count    bigint NOT NULL,
  is_quote      boolean NOT NULL DEFAULT false,
  raw           jsonb NOT NULL,
  imported_at   bigint NOT NULL
);
CREATE INDEX IF NOT EXISTS weibo_posts_created ON weibo_posts (created_at DESC, id DESC);

-- 豆瓣：所有者人物页上关联的图书作品（douban.py）。id 是豆瓣条目号，position 是人物页给的顺序（0 是最新出版的）。
-- last_seen_at 早于 kv 里 douban:last_full_list_at 的，已经不在人物页上了。raw 是接口给的原样 subject（含评分等没单列的字段）。
-- cover_file 是封面在豆瓣图床上的文件名（豆瓣换了封面就会变），cover 是下载下来的 JPEG，cover_fetched 是它下自哪个文件名；
-- 两者相等才算封面是最新的。cover_width、cover_height 是这张 JPEG 的像素尺寸，前端按它先占好位置。
-- detail 是单本书接口给的详细信息（douban.DETAIL_KEYS 那几个字段，原样），detail_at 是取的时间。
CREATE TABLE IF NOT EXISTS douban_works (
  id            text PRIMARY KEY,
  title         text NOT NULL,
  year          text NOT NULL,
  url           text NOT NULL,
  position      integer NOT NULL,
  cover_file    text,
  cover         bytea,
  cover_fetched text,
  cover_width   integer,
  cover_height  integer,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
-- 先建起来的表没有尺寸、详细信息这几列，启动时补上；尺寸由 douban.fill_sizes 在启动时从已存的封面里补算，详细信息下一轮取。
ALTER TABLE douban_works ADD COLUMN IF NOT EXISTS cover_width integer, ADD COLUMN IF NOT EXISTS cover_height integer;
ALTER TABLE douban_works ADD COLUMN IF NOT EXISTS detail jsonb, ADD COLUMN IF NOT EXISTS detail_at bigint;
-- 豆瓣人物图库（「图片」，douban.py）：所有者给代表作品配图时从这里选。id 是豆瓣的图片号，file 是图床上的文件名（换了图会变），
-- caption 是列表页上的说明（豆瓣自己截断过），width、height 是原图尺寸；image 是下载下来的 l 档 JPEG（约 1600 宽）、thumb 是 m 档（540 宽，后台缩略图），
-- image_width、image_height 是 l 档的像素尺寸，image_fetched 是下自哪个文件名（跟 file 相等才算图是最新的）。
-- title 是图详情页上完整的标题（所有者在图库里填的，没填是空串，还没取过是 null），caption 是列表页上被截断的说明；显示用 title、没有才用 caption。
-- last_seen_at 早于 kv 里 douban:photos_last_full_list_at 的，已经不在图库里了。
CREATE TABLE IF NOT EXISTS douban_photos (
  id            text PRIMARY KEY,
  file          text NOT NULL,
  caption       text NOT NULL DEFAULT '',
  width         integer,
  height        integer,
  position      integer NOT NULL,
  image         bytea,
  thumb         bytea,
  image_width   integer,
  image_height  integer,
  image_fetched text,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
ALTER TABLE douban_photos ADD COLUMN IF NOT EXISTS title text;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__READER__') THEN
    GRANT SELECT ON douban_photos TO __READER__;
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS zhihu_contents_likes ON zhihu_contents (like_count DESC, id DESC);

-- 豆瓣：所有者写的评论（douban_reviews.py）。id 是豆瓣评论号，kind 是 book / movie / music（书评、影评、乐评）。
-- 列表接口给标题、摘要（纯文本）、打的星（rating，没打是 null）和计数，全文（HTML）另取存在 content。
-- edited 是豆瓣给的修改时间（没改过就是发表时间），content_for 是全文取自哪个 edited，两者不等就重取。
-- last_seen_at 早于 kv 里 douban_reviews:last_full_list_at 的，已经删了或不公开了。raw 是列表接口给的原样条目。
-- Flickr：所有者相册里的照片和视频（flickr.py）。id 是 Flickr 的照片号，media 是 photo / video。
-- sizes 是各尺寸的地址和像素尺寸（m / z / l / o，Flickr 没给的尺寸没有键），地址是 live.staticflickr.com 上的公开文件，
-- 前端经本站的图片代理取，这边不存图。date_taken 是相机本地时间的文本（Flickr 不给时区），uploaded_at、updated_at 是 Unix 秒。
-- last_seen_at 早于 kv 里 flickr:last_full_list_at 的，已经不在照片流里了（删了或设为不公开）。raw 是接口给的原样条目。
CREATE TABLE IF NOT EXISTS flickr_photos (
  id            text PRIMARY KEY,
  title         text NOT NULL,
  description   text NOT NULL,
  media         text NOT NULL,
  date_taken    text NOT NULL,
  uploaded_at   bigint NOT NULL,
  updated_at    bigint NOT NULL,
  tags          jsonb NOT NULL,
  sizes         jsonb NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
CREATE INDEX IF NOT EXISTS flickr_photos_taken ON flickr_photos (date_taken DESC, id DESC);
-- B站（bilibili.py）：所有者的投稿。bvid 是 B站的视频号（BV 开头），cover 是 i0.hdslb.com 上的封面地址（前端经图片代理取），
-- duration 是秒，published_at 是发布时间（Unix 秒）。last_seen_at 早于 kv 里 bilibili:last_full_list_at 的，已经删了或不公开了。
-- raw 是接口给的原样条目（投稿列表、合集或系列里最后看到的那一份）。
CREATE TABLE IF NOT EXISTS bilibili_videos (
  bvid          text PRIMARY KEY,
  aid           bigint NOT NULL,
  title         text NOT NULL,
  description   text NOT NULL,
  cover         text NOT NULL,
  duration      integer NOT NULL,
  published_at  bigint NOT NULL,
  view_count    bigint,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
CREATE INDEX IF NOT EXISTS bilibili_videos_published ON bilibili_videos (published_at DESC, bvid DESC);
-- 嵌入播放器要的第一 P 的 cid（bilibili_cid.py 取，只取一次）：cid_at 是取到的时间，没取到两样都是 null。
ALTER TABLE bilibili_videos ADD COLUMN IF NOT EXISTS cid bigint, ADD COLUMN IF NOT EXISTS cid_at bigint;
-- B站合集（kind = season，id 是 ss<合集号>）和系列（kind = series，id 是 sr<系列号>）：两种号各自编号，加前缀免得撞。
-- videos 是里面的视频号，按里面的顺序；position 是在所有者空间里的顺序。cover 没设的是第一个视频的封面。
-- last_seen_at 早于 kv 里 bilibili:collections_last_full_list_at 的，已经删了。
CREATE TABLE IF NOT EXISTS bilibili_collections (
  id            text PRIMARY KEY,
  kind          text NOT NULL,
  name          text NOT NULL,
  description   text NOT NULL,
  cover         text NOT NULL,
  position      integer NOT NULL,
  videos        jsonb NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
-- YouTube（youtube.py）：所有者频道的公开视频。id 是 YouTube 的视频号（11 位），thumbnail 是 i.ytimg.com 上最大那一档缩略图的地址
-- 和像素尺寸，duration 是秒，published_at 是发布时间（Unix 秒）。last_seen_at 早于 kv 里 youtube:last_full_list_at 的，已经删了或不公开了。
-- 跟 B站视频的配对不在这里：是所有者在后台手工配的，存在各站点的库里（api.py 的 video_pairs）。
CREATE TABLE IF NOT EXISTS youtube_videos (
  id               text PRIMARY KEY,
  title            text NOT NULL,
  description      text NOT NULL,
  thumbnail        text NOT NULL,
  thumbnail_width  integer NOT NULL,
  thumbnail_height integer NOT NULL,
  duration         integer NOT NULL,
  published_at     bigint NOT NULL,
  raw              jsonb NOT NULL,
  first_seen_at    bigint NOT NULL,
  last_seen_at     bigint NOT NULL
);
-- 知乎视频的封面和时长（zhihu_video.py）：官方 zhihu-cli 不给，用知乎网页的接口按视频号取。id 同 zhihu_contents.id（zvideo:<号>），
-- 视频本身（标题、发布时间、赞同数）在 zhihu_contents 里；cover 是知乎图床上的封面地址，width / height 是接口给的视频画面尺寸
-- （封面跟画面同比例；接口没给是 0），duration 是秒，raw 是网页接口的原始响应，fetched_at 是最近一次取到的时间。
CREATE TABLE IF NOT EXISTS zhihu_videos (
  id          text PRIMARY KEY,
  cover       text NOT NULL,
  width       integer NOT NULL,
  height      integer NOT NULL,
  duration    integer NOT NULL,
  raw         jsonb NOT NULL,
  fetched_at  bigint NOT NULL
);
-- 接口进程用只读角色（config.json 的 instance.db_reader_role） 连数据源库，新表要给它读的权限（测试库里没有这个角色就跳过）。
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__READER__') THEN
    GRANT SELECT ON bilibili_videos, bilibili_collections, youtube_videos, zhihu_videos TO __READER__;
  END IF;
END $$;
-- 拍摄参数和地点（flickr_details.py）：exif 是 {"camera": Flickr 认出的相机名, "tags": {EXIF 字段名: 原样文本}}，
-- location 是经纬度、精度和各级地点名（没有地点是 null）。只取一次：exif_for 是取 EXIF 时照片文件的 secret（Flickr 换了文件才变），
-- location_for 是取地点时的经纬度 [纬度, 经度]（没有地点是 [0, 0]），照片列表里的这两样跟它们对不上才重取。details_at 是最后一次取的时间。
ALTER TABLE flickr_photos ADD COLUMN IF NOT EXISTS exif jsonb, ADD COLUMN IF NOT EXISTS location jsonb,
  ADD COLUMN IF NOT EXISTS exif_for text, ADD COLUMN IF NOT EXISTS location_for jsonb, ADD COLUMN IF NOT EXISTS details_at bigint;
-- 库里还有 details_for（按修改时间判断要不要重取的记法）时：取过的照片照上面的记法补上（取的就是现在这个文件、这个地点），
-- 取过的不因为换了记法再取一遍；补完去掉那一列（它只是取数时记下的修改时间，修改时间本身还在 updated_at 里）。
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_schema = current_schema() AND table_name = 'flickr_photos' AND column_name = 'details_for') THEN
    UPDATE flickr_photos SET exif_for = raw->>'secret',
      location_for = CASE WHEN location IS NULL THEN '[0, 0]'::jsonb ELSE jsonb_build_array(location->'latitude', location->'longitude') END
      WHERE details_for IS NOT NULL;
    ALTER TABLE flickr_photos DROP COLUMN details_for;
  END IF;
END $$;

-- Flickr 的相册（接口里叫 photoset）。position 是在所有者相册列表里的顺序（0 排最前），primary_photo 是封面那张照片的号
-- （尺寸到 flickr_photos 里找）。photos 是相册里的照片号，按相册里的顺序；photos_for 是取成员时相册的 updated_at，
-- 两者不等（或 photos 还是 null）就重取成员。last_seen_at 早于 kv 里 flickr:albums_last_full_list_at 的，已经删了或不公开了。
CREATE TABLE IF NOT EXISTS flickr_albums (
  id            text PRIMARY KEY,
  owner         text NOT NULL,
  title         text NOT NULL,
  description   text NOT NULL,
  position      integer NOT NULL,
  primary_photo text NOT NULL,
  photo_count   integer NOT NULL,
  video_count   integer NOT NULL,
  created_at    bigint NOT NULL,
  updated_at    bigint NOT NULL,
  photos        jsonb,
  photos_for    bigint,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);

-- Piwigo 的公开照片和相册（piwigo.py）：跟上面两张同样的结构，接口共用一套查询；raw 里有各档缩略图的路径和评论。
CREATE TABLE IF NOT EXISTS piwigo_photos (LIKE flickr_photos INCLUDING ALL);
CREATE TABLE IF NOT EXISTS piwigo_albums (LIKE flickr_albums INCLUDING ALL);

-- Flickr 的合集：整棵树展开成一行一个。parent_id 是父合集（顶层是 null），position 是在兄弟里的顺序，
-- albums 是直接放在这个合集里的相册号（按 Flickr 上的顺序）。icon_large、icon_small 是 Flickr 给合集拼的封面图地址。
-- last_seen_at 早于 kv 里 flickr:collections_last_full_list_at 的，已经删了。raw 是接口给的原样条目（不含子合集）。
CREATE TABLE IF NOT EXISTS flickr_collections (
  id            text PRIMARY KEY,
  owner         text NOT NULL,
  parent_id     text,
  position      integer NOT NULL,
  title         text NOT NULL,
  description   text NOT NULL,
  albums        jsonb NOT NULL,
  icon_large    text NOT NULL,
  icon_small    text NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);

CREATE TABLE IF NOT EXISTS douban_reviews (
  id            text PRIMARY KEY,
  kind          text NOT NULL,
  url           text NOT NULL,
  title         text NOT NULL,
  summary       text NOT NULL,
  created_at    bigint NOT NULL,
  edited        text NOT NULL,
  rating        integer,
  useful_count  bigint NOT NULL,
  comment_count bigint NOT NULL,
  subject_id    text NOT NULL,
  subject_title text NOT NULL,
  raw           jsonb NOT NULL,
  content       text,
  content_for   text,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);

-- WordPress（wordpress.py）：所有者自己的 WordPress（多站点，内网的 wp）里各站点已发布的文章和页面。
-- site 是站点在多站点里的路径（主站是空串，其余如 asahi）。站点的名字和副标题在 wordpress_sites；
-- last_seen_at 早于 kv 里 wordpress:last_full_list_at 的站点已经不可用（删了、归档了），文章、分类、媒体也是这样判断没了。
CREATE TABLE IF NOT EXISTS wordpress_sites (
  site          text PRIMARY KEY,
  name          text NOT NULL,
  description   text NOT NULL,
  url           text NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
-- 文章（kind = post）和页面（kind = page），只有已发布的：接口不登录时只给这些，撤回、删掉的下一轮就不在列表里了。
-- title、excerpt、content 是 WordPress 渲染好的 HTML（自动分段、短代码都处理过）。modified 是这一行取数时 WordPress 给的修改时间
-- （GMT，原样文本），列表里的跟它不一样就重取；published_at、modified_at 是 Unix 秒。
-- categories、tags 是分类、标签的号（名字在 wordpress_terms），featured_media 是特色图片的媒体号（0 是没有）。raw 是接口给的原样条目（不含正文）。
CREATE TABLE IF NOT EXISTS wordpress_posts (
  site           text NOT NULL,
  id             bigint NOT NULL,
  kind           text NOT NULL,
  slug           text NOT NULL,
  link           text NOT NULL,
  title          text NOT NULL,
  excerpt        text NOT NULL,
  content        text NOT NULL,
  published_at   bigint NOT NULL,
  modified_at    bigint NOT NULL,
  modified       text NOT NULL,
  categories     jsonb NOT NULL,
  tags           jsonb NOT NULL,
  featured_media bigint NOT NULL,
  sticky         boolean NOT NULL,
  format         text NOT NULL,
  raw            jsonb NOT NULL,
  first_seen_at  bigint NOT NULL,
  last_seen_at   bigint NOT NULL,
  PRIMARY KEY (site, id)
);
CREATE INDEX IF NOT EXISTS wordpress_posts_published ON wordpress_posts (published_at DESC, site, id DESC);
-- 分类（taxonomy = category）和标签（post_tag）。count 是 WordPress 数的已发布文章数。
CREATE TABLE IF NOT EXISTS wordpress_terms (
  site          text NOT NULL,
  taxonomy      text NOT NULL,
  id            bigint NOT NULL,
  name          text NOT NULL,
  slug          text NOT NULL,
  parent        bigint NOT NULL,
  count         integer NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL,
  PRIMARY KEY (site, taxonomy, id)
);
-- 媒体库里公开的文件：附在已发布的文章上的，和没附在哪篇上的（post 是它附在哪篇上，0 是没附）；附在没发布的文章上的接口不给。
-- path 是原文件在程序里的地址（/wp-content/uploads/…，多站点的带 sites/<站点号>/），sizes 是 WordPress 生成的各档缩略图
-- {档名: {path, width, height}}；不是图片的没有宽高（0）。图不存，要用时按 path 到 wp 现取，只取这张表里有的。
CREATE TABLE IF NOT EXISTS wordpress_media (
  site          text NOT NULL,
  id            bigint NOT NULL,
  post          bigint NOT NULL,
  mime          text NOT NULL,
  path          text NOT NULL,
  width         integer NOT NULL,
  height        integer NOT NULL,
  alt           text NOT NULL,
  title         text NOT NULL,
  sizes         jsonb NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL,
  PRIMARY KEY (site, id)
);

-- MediaWiki（mediawiki.py）：所有者自己的维基（内网的 mediawiki）。id 是页面号，ns 是名字空间号（0 正文、6 文件、14 分类），
-- title 带名字空间前缀（接口给的样子）。touched 是这一行取数时维基给的「页面上次失效的时间」（自己改了、它用到的页面变了都会动），
-- 列表里的跟它不一样就重取。html 是解析好的正文，wikitext 是源码，display_title 是显示用的标题（HTML），
-- categories 是所属分类（不带前缀、不含隐藏分类），links 是正文里的站内链接 [{ns, title, exists}]，images 是用到的文件名，sections 是章节。
-- redirect_to 是重定向的目标（不是重定向就是 null）。edited_at 是最后一次编辑的时间（Unix 秒），revid 是那一版的号；
-- created_at 是第一版的时间（页面的创建时间），抓取任务把还空着的逐页补上。
-- last_seen_at 早于 kv 里 mediawiki:last_full_list_at 的，页面已经删了。raw 是列表接口给的原样条目。
CREATE TABLE IF NOT EXISTS mediawiki_pages (
  id            bigint PRIMARY KEY,
  ns            integer NOT NULL,
  title         text NOT NULL,
  touched       text NOT NULL,
  revid         bigint NOT NULL,
  edited_at     bigint NOT NULL,
  length        integer NOT NULL,
  redirect_to   text,
  display_title text NOT NULL,
  html          text NOT NULL,
  wikitext      text NOT NULL,
  categories    jsonb NOT NULL,
  links         jsonb NOT NULL,
  images        jsonb NOT NULL,
  sections      jsonb NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
ALTER TABLE mediawiki_pages ADD COLUMN IF NOT EXISTS created_at bigint;
CREATE INDEX IF NOT EXISTS mediawiki_pages_title ON mediawiki_pages (ns, title);
-- 维基里上传的文件。name 是文件名（不带「文件:」前缀，空格写成下划线），path 是原图在程序里的地址（/images/ 下按 hash 分的两层目录，
-- 接口给的样子：非 ASCII 的文件名是百分号编码的）。
-- 图不存，要用时按 path 到 mediawiki 现取。last_seen_at 早于 kv 里 mediawiki:last_full_list_at 的，文件已经删了。
CREATE TABLE IF NOT EXISTS mediawiki_files (
  name          text PRIMARY KEY,
  path          text NOT NULL,
  width         integer NOT NULL,
  height        integer NOT NULL,
  size          bigint NOT NULL,
  mime          text NOT NULL,
  sha1          text NOT NULL,
  uploaded_at   bigint NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__READER__') THEN
    GRANT SELECT ON wordpress_sites, wordpress_posts, wordpress_terms, wordpress_media, mediawiki_pages, mediawiki_files TO __READER__;
  END IF;
END $$;

-- Instagram：所有者账号发的帖子（instagram.py）。id 是接口给的媒体号，shortcode 是帖子地址 /p/{shortcode}/ 里那段（前端的照片页用它），
-- media 是 IMAGE / VIDEO / CAROUSEL_ALBUM；视频只存封面不存视频本身（点了去 Instagram 看）。posted_at 是发布时间的 Unix 秒。
-- children 是轮播帖里每一张的 [{id, media}]，顺序就是帖子里的顺序；每张图（帖子自己的封面和轮播里的每一张）存在 instagram_files，
-- 因为接口给的图地址会过期，只有存下来才一直看得到。last_seen_at 早于 kv 里 instagram:last_full_list_at 的，已经删了或设为隐藏。
-- raw 是接口给的原样条目（不含会过期的图地址）。
CREATE TABLE IF NOT EXISTS instagram_media (
  id            text PRIMARY KEY,
  shortcode     text NOT NULL,
  media         text NOT NULL,
  caption       text NOT NULL,
  permalink     text NOT NULL,
  posted_at     bigint NOT NULL,
  children      jsonb NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS instagram_media_shortcode ON instagram_media (shortcode);
CREATE INDEX IF NOT EXISTS instagram_media_posted ON instagram_media (posted_at DESC, id DESC);
-- 下载下来的图。id 是帖子或轮播里某一张的媒体号；width、height 读不出来是 null。
CREATE TABLE IF NOT EXISTS instagram_files (
  id        text PRIMARY KEY,
  mime      text NOT NULL,
  data      bytea NOT NULL,
  width     integer,
  height    integer,
  fetched_at bigint NOT NULL
);
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__READER__') THEN
    GRANT SELECT ON instagram_media, instagram_files TO __READER__;
  END IF;
END $$;

-- Wikimedia Commons：所有者账号上传的图片和视频（commons.py）。id 是文件页的页面号，name 是文件名（下划线写法，不带 File:），title 是拿文件名去掉扩展名当的标题，
-- media 是 image / video，width、height 是缩略图的尺寸，uploaded_at 是上传时间（Unix 秒）。usage 是 Commons 的 globalusage 里 Wikipedia 的条目页
-- [{wiki 域名, title, url}]；linked 是 usage 没有记录的视频到各语言版本里搜到、核对过的页面（格式同 usage），linked_checked_at 是上次搜的时间（没搜过是 null）。
-- 缩略图下载下来存在 thumb（thumb_src 是接口给的最新地址，thumb_from 是现存那张的来源地址，两个不一样就重下）；只给有页面在用的文件下载。
-- last_seen_at 早于 kv 里 commons:last_full_list_at 的，已经删了或不是这个账号上传的了。
CREATE TABLE IF NOT EXISTS commons_files (
  id                bigint PRIMARY KEY,
  name              text NOT NULL,
  title             text NOT NULL,
  media             text NOT NULL,
  mime              text NOT NULL,
  width             integer,
  height            integer,
  uploaded_at       bigint NOT NULL,
  usage             jsonb NOT NULL,
  linked            jsonb NOT NULL,
  linked_checked_at bigint,
  thumb_src         text NOT NULL,
  thumb_from        text,
  thumb             bytea,
  thumb_mime        text,
  fetched_at        bigint,
  first_seen_at     bigint NOT NULL,
  last_seen_at      bigint NOT NULL
);
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__READER__') THEN
    GRANT SELECT ON commons_files TO __READER__;
  END IF;
END $$;

-- 微信公众号：所有者认证号的文章（wechat.py）。一次发布（或一个素材）里可以有好几篇（头条、次条），每篇一行：article_id 是发布号（素材是素材号），
-- source 是 publish（已发布）或 material（素材库图文），idx 是它里面的第几篇，id 是 article_id 和 idx 的哈希前 12 位（本站用）。content 是接口给的正文 HTML，原样存着（整理成本站的样子是读的时候的事）；thumb_url 是封面图地址，
-- url 是公众号上的原文地址。created_at、updated_at 是 Unix 秒。last_seen_at 早于 kv 里 wechat:last_full_list_at 的，已经不在发布列表里了。
-- raw 是接口给的原样条目（不含正文）。
CREATE TABLE IF NOT EXISTS wechat_articles (
  id                 text PRIMARY KEY,
  article_id         text NOT NULL,
  idx                integer NOT NULL,
  source             text NOT NULL DEFAULT 'publish',
  title              text NOT NULL,
  author             text NOT NULL,
  digest             text NOT NULL,
  content            text NOT NULL,
  content_source_url text NOT NULL,
  thumb_url          text NOT NULL,
  url                text NOT NULL,
  is_deleted         boolean NOT NULL,
  created_at         bigint NOT NULL,
  updated_at         bigint NOT NULL,
  raw                jsonb NOT NULL,
  first_seen_at      bigint NOT NULL,
  last_seen_at       bigint NOT NULL
);
-- 先建起来的表没有 source 列，启动时补上。
ALTER TABLE wechat_articles ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'publish';
CREATE UNIQUE INDEX IF NOT EXISTS wechat_articles_pub ON wechat_articles (article_id, idx);
CREATE INDEX IF NOT EXISTS wechat_articles_created ON wechat_articles (created_at DESC, id DESC);
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__READER__') THEN
    GRANT SELECT ON wechat_articles TO __READER__;
  END IF;
END $$;
-- GitHub（github.py）：所有者组织的公开仓库。id 是 GitHub 的仓库号（改了名不变），name 是仓库名（地址里的那段），language 是 GitHub 认的主要语言
-- （认不出是空串），topics 是仓库的话题标签，size 是 GitHub 给的大小（KB，空仓库是 0），created_at、pushed_at 是建仓库、最近一次推送的时间（Unix 秒）。
-- raw 是接口给的原样条目。last_seen_at 早于 kv 里 github:last_full_list_at 的，已经删了或不公开了。
CREATE TABLE IF NOT EXISTS github_repos (
  id            bigint PRIMARY KEY,
  name          text NOT NULL,
  description   text NOT NULL,
  language      text NOT NULL,
  homepage      text NOT NULL,
  topics        jsonb NOT NULL,
  stars         integer NOT NULL,
  fork          boolean NOT NULL,
  archived      boolean NOT NULL,
  size          integer NOT NULL,
  created_at    bigint NOT NULL,
  pushed_at     bigint NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
-- commits 是所有分支里最新的三笔提交（[{sha, message 首行, date 提交时间 Unix 秒, branch 所在分支}]，新的在前），commits_pushed_at 是取它时仓库的 pushed_at：
-- 跟现在的 pushed_at 不一样才重取；null 是还没取过。
ALTER TABLE github_repos ADD COLUMN IF NOT EXISTS commits jsonb, ADD COLUMN IF NOT EXISTS commits_pushed_at bigint;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__READER__') THEN
    GRANT SELECT ON github_repos TO __READER__;
  END IF;
END $$;

-- 豆瓣：所有者的标记（douban_interests.py），想看/在看/看过（status 是豆瓣的 mark / doing / done）。id 是豆瓣的标记号；
-- kind 是 movie / book / music（电影和剧集都在 movie 里，subtype 分 movie / tv）；rating 是打的星（1–5，没打是 null）；
-- created_at 是标记时间（Unix 秒）；subject 是列表接口给的条目摘要原样（标题、年份、封面、导演演员……），raw 是整条标记原样。
-- 封面由这边下载存在 cover，cover_fetched 是存的那张的地址，跟 cover_url 不一样就重下。
-- last_seen_at 早于 kv 里 douban_interests:last_full_list_at 的，已经删了或改成不公开了。
CREATE TABLE IF NOT EXISTS douban_interests (
  id            text PRIMARY KEY,
  kind          text NOT NULL,
  subtype       text NOT NULL,
  status        text NOT NULL,
  subject_id    text NOT NULL,
  title         text NOT NULL,
  year          text NOT NULL,
  url           text NOT NULL,
  created_at    bigint NOT NULL,
  rating        integer,
  comment       text NOT NULL,
  tags          jsonb NOT NULL,
  cover_url     text NOT NULL,
  cover         bytea,
  cover_fetched text,
  cover_width   integer,
  cover_height  integer,
  subject       jsonb NOT NULL,
  raw           jsonb NOT NULL,
  first_seen_at bigint NOT NULL,
  last_seen_at  bigint NOT NULL
);
CREATE INDEX IF NOT EXISTS douban_interests_kind ON douban_interests (kind, status, created_at DESC);
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__READER__') THEN
    GRANT SELECT ON douban_interests TO __READER__;
  END IF;
END $$;
-- 对话框的 Telegram 那一头（telegram.py）：telegram_sent 是转给所有者的每条访客消息在 Telegram 上的号（会话号 + 消息号）
-- 对应哪段对话（thread 是「站点:站点库里那段对话的随机号」）；telegram_replies 是所有者对着它们回复的（改了 text 跟着改，edited_at 是改的时间）。
-- 访客那一半在站点库（chat_conversations、chat_messages），接口进程按 thread 把两边合起来。时间都是 Unix 秒。
CREATE TABLE IF NOT EXISTS telegram_sent (
  tg_chat_id    bigint NOT NULL,
  tg_message_id bigint NOT NULL,
  thread        text NOT NULL,
  sent_at       bigint NOT NULL,
  PRIMARY KEY (tg_chat_id, tg_message_id)
);
-- mail_to：访客发这一条时要所有者的回复发邮件到哪（对话窗口里「发邮件」发来的），空的只回在对话框里。
ALTER TABLE telegram_sent ADD COLUMN IF NOT EXISTS mail_to text NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS telegram_replies (
  id            bigserial PRIMARY KEY,
  thread        text NOT NULL,
  tg_chat_id    bigint NOT NULL,
  tg_message_id bigint NOT NULL,
  text          text NOT NULL,
  created_at    bigint NOT NULL,
  edited_at     bigint,
  UNIQUE (tg_chat_id, tg_message_id)
);
CREATE INDEX IF NOT EXISTS telegram_replies_thread ON telegram_replies (thread, id);
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__READER__') THEN
    GRANT SELECT ON telegram_sent, telegram_replies TO __READER__;
  END IF;
END $$;
"""

# 站点库：kv 里放后台设置（代表作品 douban:featured、视频配对 video:pairs、思想栏的知乎摘录 thoughts:zhihu），visits 是访问统计，
# impressions 是首页的展示统计，chat_* 是对话框的对话，mail_verifications 是验证过的邮箱。
SITE_SCHEMA = KV + """
-- 访问统计（visits.py，后台的统计页用）：站点每被打开一页记一行，字段照 logflare 的统计全存（所有者定的）。
-- 前端渲染页面时就记下这一行（页面上的脚本被拦也有）；脚本跑起来再回报屏幕宽度、触屏点数、是否自动化浏览器、
-- 标题和停留时长，补进同一行（js 变 true），不另记一行。seq 只用来排同一会话里的先后。
-- session 是 IP + UA 的哈希（logflare 的算法），first_visit 是这个会话第一次出现。ref 是来源去掉协议、去掉末尾斜杠的
-- 「域名 + 路径」，空串是直接访问；ref_scheme 是 h（https）或 o（其它）。bot > 0 是脚本认出的自动化浏览器，统计时排除。
-- host 是被访问的主机名：预览站每次发布另有一个地址，统计只看后台所在的那个。
CREATE TABLE IF NOT EXISTS visits (
  id             uuid PRIMARY KEY,
  seq            bigserial,
  created_at     bigint NOT NULL,
  host           text NOT NULL DEFAULT '',
  path           text NOT NULL,
  title          text NOT NULL DEFAULT '',
  query          text NOT NULL DEFAULT '',
  ref            text NOT NULL DEFAULT '',
  ref_scheme     text NOT NULL DEFAULT '',
  session        text NOT NULL,
  first_visit    boolean NOT NULL,
  ip             text NOT NULL DEFAULT '',
  country        text NOT NULL DEFAULT '',
  region         text NOT NULL DEFAULT '',
  city           text NOT NULL DEFAULT '',
  timezone       text NOT NULL DEFAULT '',
  asn            integer,
  as_org         text NOT NULL DEFAULT '',
  colo           text NOT NULL DEFAULT '',
  latitude       double precision,
  longitude      double precision,
  language       text NOT NULL DEFAULT '',
  ua             text NOT NULL DEFAULT '',
  browser        text NOT NULL DEFAULT '',
  browser_version text NOT NULL DEFAULT '',
  os             text NOT NULL DEFAULT '',
  os_version     text NOT NULL DEFAULT '',
  device_type    text NOT NULL DEFAULT '',
  device_model   text NOT NULL DEFAULT '',
  width          integer,
  touch          integer,
  js             boolean NOT NULL DEFAULT false,
  bot            integer NOT NULL DEFAULT 0,
  duration       integer NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS visits_created ON visits (host, created_at);
CREATE INDEX IF NOT EXISTS visits_session ON visits (session, seq);

-- 展示统计：首页每次选中展示一个项目记一行（所有者 2026-11-24 要的，跟访问统计分开：点击进详情就是访问统计里那一页的访问）。
-- visit_id 是首页那次访问的编号（visits.id），首页「换一批」（via = refresh）换出来的也记在原来那次访问名下；统计时跟 visits 连起来，
-- 排除脚本认出的自动化浏览器（bot > 0），所以这里不判断是不是爬虫。kind 是项目的种类（zhihu、weibo、wordpress、wechat、instagram、flickr……），
-- item_id 是它在那个种类里的号，label 是当时显示的标题，href 是卡片链到的本站地址（统计「进入详情」按它找访问）。
CREATE TABLE IF NOT EXISTS impressions (
  id         bigserial PRIMARY KEY,
  created_at bigint NOT NULL,
  host       text NOT NULL DEFAULT '',
  visit_id   uuid NOT NULL,
  via        text NOT NULL DEFAULT 'load',
  kind       text NOT NULL,
  item_id    text NOT NULL,
  label      text NOT NULL DEFAULT '',
  href       text NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS impressions_created ON impressions (created_at);
CREATE INDEX IF NOT EXISTS impressions_item ON impressions (kind, item_id);
CREATE INDEX IF NOT EXISTS impressions_visit ON impressions (visit_id);

-- 转发给站外统计（forward.py）：这一行发给 Umami、GA4 的时间（Unix 秒），0 是不用发，null 是还没发。
-- 这段建表语句每次连接都跑，ALTER TABLE 就算列已经有了也要拿排他锁、跟正在读表的请求互相堵，所以先查列在不在。
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                 WHERE table_schema = current_schema() AND table_name = 'impressions' AND column_name = 'ga4_at') THEN
    ALTER TABLE visits ADD COLUMN IF NOT EXISTS umami_at bigint, ADD COLUMN IF NOT EXISTS ga4_at bigint;
    ALTER TABLE impressions ADD COLUMN IF NOT EXISTS umami_at bigint, ADD COLUMN IF NOT EXISTS ga4_at bigint;
  END IF;
END $$;
-- 一次渲染（打开首页或换一批）记下的行共用一个 batch。section 是卡片在首页哪一栏；variant 是更细的类型（知乎的哪个池子、书评还是影评……，
-- 没有就是空串）；scope 是换一批换的哪里（all 是点 logo 整页，否则是栏目名），打开首页的是空串。这几列是后加的，之前的行没有。
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                 WHERE table_schema = current_schema() AND table_name = 'impressions' AND column_name = 'batch') THEN
    ALTER TABLE impressions ADD COLUMN IF NOT EXISTS section text NOT NULL DEFAULT '', ADD COLUMN IF NOT EXISTS variant text NOT NULL DEFAULT '',
      ADD COLUMN IF NOT EXISTS scope text NOT NULL DEFAULT '', ADD COLUMN IF NOT EXISTS batch uuid;
  END IF;
END $$;

-- 对话框（chat.py）：访客的一段对话一行，token_hash 是访客浏览器 cookie 里那个暗号的 sha256（库里不存暗号本身），
-- thread 是这段对话的随机号，跟数据源库 telegram_replies 的 thread（「站点:随机号」）对上；name、email 是访客开始对话时留的；
-- chat_messages 是访客的每条消息：page 是发的时候在看的那一页，ip 用来限频，place 是地区（前端写好的中文），
-- tg_message_id 是转给所有者以后它在 Telegram 上的号。所有者的回复在数据源库的 telegram_replies。时间都是 Unix 秒。
CREATE TABLE IF NOT EXISTS chat_conversations (
  id         bigserial PRIMARY KEY,
  token_hash text NOT NULL UNIQUE,
  thread     text NOT NULL UNIQUE,
  created_at bigint NOT NULL,
  last_at    bigint NOT NULL
);
ALTER TABLE chat_conversations ADD COLUMN IF NOT EXISTS name text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS email text NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS chat_messages (
  id              bigserial PRIMARY KEY,
  conversation_id bigint NOT NULL REFERENCES chat_conversations (id) ON DELETE CASCADE,
  created_at      bigint NOT NULL,
  text            text NOT NULL,
  page            text NOT NULL DEFAULT '',
  ip              text NOT NULL DEFAULT '',
  place           text NOT NULL DEFAULT '',
  tg_message_id   bigint
);
CREATE INDEX IF NOT EXISTS chat_messages_conversation ON chat_messages (conversation_id, id);
CREATE INDEX IF NOT EXISTS chat_messages_ip ON chat_messages (ip, created_at);
CREATE INDEX IF NOT EXISTS chat_messages_created ON chat_messages (created_at);
-- 对话窗口里「发邮件」的邮箱验证（verify.py）：一次发信一行，email 是小写的，token_hash 是链接里随机串的 sha256，
-- done 是点开后给访客看的话；verified_at 非空的地址就是验证过的。
CREATE TABLE IF NOT EXISTS mail_verifications (
  token_hash  text PRIMARY KEY,
  email       text NOT NULL,
  ip          text NOT NULL DEFAULT '',
  done        text NOT NULL,
  created_at  bigint NOT NULL,
  verified_at bigint
);
CREATE INDEX IF NOT EXISTS mail_verifications_email ON mail_verifications (email);
"""

_KEYS = {"PGHOST": "host", "PGPORT": "port", "PGDATABASE": "dbname", "PGUSER": "user", "PGPASSWORD": "password",
         "PGOPTIONS": "options"}
# 站点名 → 凭证文件里这个站点的库句柄的前缀。
SITES = {"prod": "PROD_", "preview": "PREVIEW_"}


class NoSiteDB(Exception):
    """凭证文件里还没有这个站点的库句柄。接口不会退回去用别的库。"""


def has_handle() -> bool:
    s = load_secrets()
    return bool(s.get("PGHOST") or os.environ.get("PGHOST"))


def has_site(site: str) -> bool:
    return bool(load_secrets().get(f"{SITES[site]}PGDATABASE"))


def _connect(params: dict) -> psycopg.Connection:
    return psycopg.connect(row_factory=dict_row, connect_timeout=10, application_name="influencial", **params)


def reader_role() -> str:
    """接口进程连数据源库用的只读角色名（config.json 的 instance.db_reader_role），建表时给它授权。"""
    name = instance_setting("db_reader_role", "influencial_ro")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name):
        raise ValueError(f"instance.db_reader_role 不是合法的角色名：{name!r}")
    return name


def connect(init: bool = False) -> psycopg.Connection:
    """连数据源库。表由抓取进程启动时建（init），接口进程只读它。"""
    s = load_secrets()
    conn = _connect({kw: s[k] for k, kw in _KEYS.items() if s.get(k)})
    if init:
        conn.execute(SCHEMA.replace("__READER__", reader_role()))
        conn.commit()
    return conn


def connect_site(site: str) -> psycopg.Connection:
    """连一个站点的库，每次连上都把它的表建齐（IF NOT EXISTS，已有就不动）：站点库允许随便删改，别指望它一直是建好的样子。"""
    s = load_secrets()
    pre = SITES[site]
    if not s.get(f"{pre}PGDATABASE"):
        raise NoSiteDB(site)
    params = {kw: s[pre + k] for k, kw in _KEYS.items() if s.get(pre + k)}
    for k in ("PGHOST", "PGPORT"):
        if _KEYS[k] not in params and s.get(k):
            params[_KEYS[k]] = s[k]
    conn = _connect(params)
    conn.execute(SITE_SCHEMA)
    conn.commit()
    return conn


def kv_get(conn, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key = %s", (key,)).fetchone()
    return row["value"] if row else default


def kv_del(conn, key: str) -> None:
    conn.execute("DELETE FROM kv WHERE key = %s", (key,))
    conn.commit()


def kv_set(conn, key: str, value) -> None:
    conn.execute(
        "INSERT INTO kv (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
    conn.commit()


# 任务状态放在数据源库的 kv 里（接口进程经库读到它，抓取和接口不共用文件）。
STATUS_PREFIX = "status:"


def set_status(conn, job: str, state: str, message: str = "", **extra) -> None:
    """把一个任务的最新状态写进 kv（会提交）。

    state 取值：ok / no_secret / auth_invalid / quota / error / off（config.json 里停用了）。no_secret 和 auth_invalid 是要所有者处理的
    （交凭证、重新申请），其余会在下一轮自己恢复。store 这一项是抓取进程本身，每轮写一次当心跳。
    """
    entry = json.loads(kv_get(conn, STATUS_PREFIX + job, "{}"))
    entry.update({"state": state, "message": message, "at": now(), **extra})
    if state == "ok":
        entry["last_ok"] = entry["at"]
    kv_set(conn, STATUS_PREFIX + job, json.dumps(entry, ensure_ascii=False))


def job_statuses(conn) -> dict[str, dict]:
    rows = conn.execute("SELECT key, value FROM kv WHERE key LIKE %s", (STATUS_PREFIX + "%",)).fetchall()
    return {r["key"][len(STATUS_PREFIX):]: json.loads(r["value"]) for r in rows}


def prune_status(conn, keep: set[str]) -> None:
    """去掉已经不存在的任务留下的状态，免得 /v1/status 里一直挂着过时的条目。"""
    gone = [STATUS_PREFIX + k for k in job_statuses(conn) if k not in keep]
    if gone:
        conn.execute("DELETE FROM kv WHERE key = ANY(%s)", (gone,))
        conn.commit()
