<?php
/*
Plugin Name: influencial
Version: 1
Description: 网站要用、Piwigo 自带接口没有的几样（见仓库 piwigo/README.md）。
*/
if (!defined('PHPWG_ROOT_PATH')) die('Hacking attempt!');

add_event_handler('ws_add_methods', 'influencial_ws_methods');
add_event_handler('create_virtual_category', 'influencial_album_created');

function influencial_table()
{
  return $GLOBALS['prefixeTable'].'influencial_flickr';
}

function influencial_license_table()
{
  return $GLOBALS['prefixeTable'].'influencial_license';
}

// Piwigo 的相册没有创建时间和浏览次数。
function influencial_album_table()
{
  return $GLOBALS['prefixeTable'].'influencial_album';
}

// 新建相册时记下时间（导入的旧相册之后用 Flickr 记的改掉）。
function influencial_album_created($category)
{
  pwg_query('INSERT IGNORE INTO `'.influencial_album_table().'` (category_id, created) VALUES ('.(int)$category['id'].', NOW())');
}

function influencial_ws_methods($arr)
{
  $s = &$arr[0];
  $admin = array('admin_only' => true, 'post_only' => true);
  $id = array('type' => WS_TYPE_ID);
  $opt = array('default' => null);
  $s->addMethod('influencial.setup', 'influencial_setup', array(), '建对照表，表换成 InnoDB、文字列换成 utf8mb4，关掉注册', null, $admin);
  $s->addMethod('influencial.sizes', 'influencial_sizes', array('force' => $opt), '11 档缩略图设成 Flickr 的大小、JPEG 质量 85；有变化的档清掉缓存', null, $admin);
  $s->addMethod('influencial.photo.set', 'influencial_photo_set', array('image_id' => $id, 'date_available' => array(), 'rotation' => $opt),
    '改发布时间和旋转（0-3，逆时针的 90 度个数）', null, $admin);
  $s->addMethod('influencial.photo.merge', 'influencial_photo_merge', array('image_id' => $id, 'latitude' => $opt, 'longitude' => $opt, 'hit' => $opt),
    '写拍摄坐标（十进制度）和浏览次数', null, $admin);
  $s->addMethod('influencial.album.set', 'influencial_album_set', array('category_id' => $id, 'created' => array(), 'hit' => array()),
    '记相册的创建时间（按容器时区）和浏览次数', null, $admin);
  $s->addMethod('influencial.license.all', 'influencial_license_all', array('license' => array()), '给库里每张照片、视频记上同一个授权协议', null, $admin);
  $s->addMethod('influencial.photo.check', 'influencial_photo_check', array('image_id' => array('type' => WS_TYPE_ID, 'flags' => WS_PARAM_FORCE_ARRAY)),
    '原图文件现算的 MD5 和库里的字段', null, $admin);
  $s->addMethod('influencial.video.put', 'influencial_video_put', array('image_id' => $id, 'kind' => array(), 'chunk' => array('default' => 0), 'chunks' => array('default' => 1)),
    '给一个视频放网页能播的版本（kind=web，可分块，字段 file）或封面图（kind=poster）', null, $admin);

  // 网站有人打开照片页、相册页时加 1（只读用户唯一能改的东西）。
  $s->addMethod('influencial.hit', 'influencial_hit', array('kind' => array(), 'id' => $id), '浏览次数加 1', null, array('post_only' => true));

  // 下面三个给网站同步用，登录的普通用户就能调，只给它看得到的（级别、相册权限）。
  $s->addMethod('influencial.site.photos', 'influencial_site_photos', array('offset' => array('default' => 0), 'limit' => array('default' => 500)),
    '看得到的照片：字段和各档缩略图的地址、尺寸');
  $s->addMethod('influencial.site.albums', 'influencial_site_albums', array(), '看得到的相册（含层级）、成员顺序、评论、相册另外所在的合集');
  $s->addMethod('influencial.site.exif', 'influencial_site_exif', array('image_id' => array('type' => WS_TYPE_ID, 'flags' => WS_PARAM_FORCE_ARRAY)),
    '原图里的相机参数和坐标，导入的照片带原来的 Flickr 号');
  $s->addMethod('influencial.map.set', 'influencial_map_set', array('kind' => array(), 'flickr_id' => array(), 'piwigo_id' => $id, 'taken_offset' => $opt),
    '记一条 Flickr 编号对照', null, $admin);
  $s->addMethod('influencial.map.also', 'influencial_map_also', array('album_id' => $id, 'collection_id' => $id),
    '记一本相册另外所在的合集（相册只能有一个上层，第二个记在这里）', null, $admin);
  $s->addMethod('influencial.map.list', 'influencial_map_list', array(), 'Flickr 编号对照全表', null, $admin);
  $s->addMethod('influencial.comment.import', 'influencial_comment_import',
    array('image_id' => $id, 'date' => array(), 'author' => array(), 'content' => array(), 'source' => array()),
    '按原来的时间和作者导入一条旧评论；同一个 source 只导一次', null, $admin);
}

// 请求参数进来时 Piwigo 已经 addslashes 过，可以直接拼进 SQL；数字和日期另外核格式。
function influencial_date_ok($v)
{
  return preg_match('/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/', $v);
}

// 11 档缩略图设成 Flickr 的大小（所有者定的）：方块 150，其余是长边，一档对一档。
function influencial_sizes($params, &$service)
{
  include_once(PHPWG_ROOT_PATH.'admin/include/functions.php');
  $want = array(IMG_SQUARE => SizingParams::square(150, 150));
  foreach (array(IMG_THUMB => 100, IMG_XXSMALL => 240, IMG_XSMALL => 320, IMG_SMALL => 400, IMG_MEDIUM => 500,
    IMG_LARGE => 640, IMG_XLARGE => 800, IMG_XXLARGE => 1024, IMG_3XLARGE => 1600, IMG_4XLARGE => 2048) as $type => $edge)
  {
    $want[$type] = SizingParams::classic($edge, $edge);
  }
  $old = ImageStdParams::get_defined_type_map();
  $map = array();
  $changed = array();
  // 默认 95 太大（1024 宽的三百多 KB），手机上慢。
  $requality = 85 != ImageStdParams::$quality || $params['force'];
  ImageStdParams::$quality = 85;
  foreach ($want as $type => $sizing)
  {
    $new = new DerivativeParams($sizing);
    ImageStdParams::apply_global($new);
    if (!$requality && isset($old[$type]) && $old[$type]->sizing->ideal_size == $new->sizing->ideal_size)
    {
      $new->last_mod_time = $old[$type]->last_mod_time;
    }
    else
    {
      $new->last_mod_time = time();
      $changed[] = $type;
    }
    $map[$type] = $new;
  }
  ImageStdParams::set_and_save($map);
  ImageStdParams::set_and_save_disabled(array());
  if (count($changed))
  {
    clear_derivative_cache($changed);
  }
  $sizes = array();
  foreach (ImageStdParams::get_defined_type_map() as $type => $p)
  {
    $sizes[$type] = $p->sizing->ideal_size;
  }
  return array('sizes' => $sizes, 'changed' => $changed);
}

function influencial_hit($params, &$service)
{
  if (is_a_guest()) return new PwgError(401, 'Access denied');
  $id = (int)$params['id'];
  if ('photo' == $params['kind'])
  {
    // lastmodified 原样：它变了网站会当成照片改过，重取缓存的图。只算公开的。
    pwg_query('UPDATE '.IMAGES_TABLE.' SET hit = hit + 1, lastmodified = lastmodified WHERE id = '.$id.' AND level = 0');
  }
  elseif ('album' == $params['kind'])
  {
    pwg_query('UPDATE `'.influencial_album_table().'` SET hit = hit + 1 WHERE category_id = '.$id);
  }
  else
  {
    return new PwgError(400, 'kind');
  }
  return true;
}

function influencial_album_set($params, &$service)
{
  if (!influencial_date_ok($params['created'])) return new PwgError(400, 'created');
  if (!ctype_digit((string)$params['hit'])) return new PwgError(400, 'hit');
  pwg_query('INSERT INTO `'.influencial_album_table().'` (category_id, created, hit) VALUES ('.(int)$params['category_id'].", '".$params['created']."', ".
    (int)$params['hit'].') ON DUPLICATE KEY UPDATE created = VALUES(created), hit = VALUES(hit)');
  return true;
}

function influencial_license_all($params, &$service)
{
  $license = $params['license'];
  if (!preg_match('/^[a-z0-9.-]{2,20}$/', $license)) return new PwgError(400, 'license');
  pwg_query('INSERT INTO `'.influencial_license_table().'` (image_id, license) SELECT id, \''.$license.'\' FROM '.IMAGES_TABLE.
    ' ON DUPLICATE KEY UPDATE license = VALUES(license)');
  $count = query2array('SELECT COUNT(*) AS n FROM `'.influencial_license_table().'`');
  return array('images' => (int)$count[0]['n']);
}

function influencial_setup($params, &$service)
{
  global $prefixeTable;
  pwg_query('CREATE TABLE IF NOT EXISTS `'.influencial_table().'` (
    kind varchar(10) NOT NULL, flickr_id varchar(64) NOT NULL, piwigo_id int unsigned NOT NULL, taken_offset varchar(6) DEFAULT NULL,
    PRIMARY KEY (kind, flickr_id), KEY (kind, piwigo_id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4');
  pwg_query('CREATE TABLE IF NOT EXISTS `'.influencial_table().'_also` (
    album_id int unsigned NOT NULL, collection_id int unsigned NOT NULL, PRIMARY KEY (album_id, collection_id)) ENGINE=InnoDB');
  pwg_query('CREATE TABLE IF NOT EXISTS `'.influencial_license_table().'` (
    image_id int unsigned NOT NULL PRIMARY KEY, license varchar(20) NOT NULL) ENGINE=InnoDB');
  pwg_query('CREATE TABLE IF NOT EXISTS `'.influencial_album_table().'` (
    category_id int unsigned NOT NULL PRIMARY KEY, created datetime NOT NULL, hit int unsigned NOT NULL DEFAULT 0) ENGINE=InnoDB');
  $tables = array();
  $result = pwg_query("SHOW TABLE STATUS LIKE '".$prefixeTable."%'");
  while ($row = pwg_db_fetch_assoc($result))
  {
    if ('InnoDB' != $row['Engine']) $tables[] = $row['Name'];
  }
  foreach ($tables as $t) pwg_query('ALTER TABLE `'.$t.'` ENGINE=InnoDB');
  $text = array('images' => array('name', 'comment', 'author'), 'categories' => array('name', 'comment'),
    'comments' => array('author', 'content'), 'tags' => array('name'));
  $changed = 0;
  foreach ($text as $table => $columns)
  {
    $result = pwg_query('SHOW FULL COLUMNS FROM `'.$prefixeTable.$table.'`');
    while ($c = pwg_db_fetch_assoc($result))
    {
      if (!in_array($c['Field'], $columns) or 0 === strpos($c['Collation'], 'utf8mb4')) continue;
      $default = null === $c['Default'] || 'NULL' === $c['Default'] ? ('YES' == $c['Null'] ? ' DEFAULT NULL' : '') : " DEFAULT '".addslashes(trim($c['Default'], "'"))."'";
      pwg_query('ALTER TABLE `'.$prefixeTable.$table.'` MODIFY `'.$c['Field'].'` '.$c['Type'].' CHARACTER SET utf8mb4'.('NO' == $c['Null'] ? ' NOT NULL' : '').$default);
      $changed++;
    }
  }
  conf_update_param('allow_user_registration', 'false');
  return array('engine_changed' => count($tables), 'columns_changed' => $changed);
}

function influencial_photo_merge($params, &$service)
{
  $set = array();
  $lat = $params['latitude'];
  $lon = $params['longitude'];
  if (null !== $lat || null !== $lon)
  {
    if (!is_numeric($lat) || !is_numeric($lon) || abs($lat) > 90 || abs($lon) > 180) return new PwgError(400, 'latitude/longitude');
    $set[] = 'latitude = '.(float)$lat;
    $set[] = 'longitude = '.(float)$lon;
  }
  if (null !== $params['hit'])
  {
    if (!ctype_digit((string)$params['hit'])) return new PwgError(400, 'hit');
    $set[] = 'hit = '.(int)$params['hit'];
  }
  if (!count($set)) return false;
  pwg_query('UPDATE '.IMAGES_TABLE.' SET '.implode(', ', $set).' WHERE id = '.(int)$params['image_id']);
  return true;
}

function influencial_photo_set($params, &$service)
{
  if (!influencial_date_ok($params['date_available'])) return new PwgError(400, 'date_available');
  $data = array('date_available' => $params['date_available']);
  if (null !== $params['rotation'])
  {
    if (!preg_match('/^[0-3]$/', $params['rotation'])) return new PwgError(400, 'rotation');
    $data['rotation'] = $params['rotation'];
  }
  $set = array();
  foreach ($data as $k => $v) $set[] = $k." = '".$v."'";
  pwg_query('UPDATE '.IMAGES_TABLE.' SET '.implode(', ', $set).' WHERE id = '.(int)$params['image_id']);
  return true;
}

function influencial_photo_check($params, &$service)
{
  $result = pwg_query('SELECT id, path, md5sum, rotation, width, height, level, date_creation, date_available, name, comment FROM '.IMAGES_TABLE.
    ' WHERE id IN ('.implode(',', array_map('intval', $params['image_id'])).')');
  $out = array();
  while ($row = pwg_db_fetch_assoc($result))
  {
    $file = PHPWG_ROOT_PATH.$row['path'];
    $row['file_md5'] = is_file($file) ? md5_file($file) : null;
    $web = PHPWG_ROOT_PATH.influencial_web_video($row['id']);
    $row['web_md5'] = is_file($web) ? md5_file($web) : null;
    $out[] = $row;
  }
  return array('images' => $out);
}

function influencial_map_set($params, &$service)
{
  if (!in_array($params['kind'], array('photo', 'album', 'collection'))) return new PwgError(400, 'kind');
  if (!preg_match('/^[0-9-]{1,64}$/', $params['flickr_id'])) return new PwgError(400, 'flickr_id');
  $offset = 'NULL';
  if (null !== $params['taken_offset'] and '' !== $params['taken_offset'])
  {
    if (!preg_match('/^[+-]\d\d:\d\d$/', $params['taken_offset'])) return new PwgError(400, 'taken_offset');
    $offset = "'".$params['taken_offset']."'";
  }
  pwg_query('REPLACE INTO `'.influencial_table()."` (kind, flickr_id, piwigo_id, taken_offset) VALUES ('".$params['kind']."', '".$params['flickr_id']."', ".
    (int)$params['piwigo_id'].', '.$offset.')');
  return true;
}

function influencial_map_also($params, &$service)
{
  pwg_query('REPLACE INTO `'.influencial_table().'_also` (album_id, collection_id) VALUES ('.(int)$params['album_id'].', '.(int)$params['collection_id'].')');
  return true;
}

function influencial_map_list($params, &$service)
{
  return array('rows' => query2array('SELECT kind, flickr_id, piwigo_id, taken_offset FROM `'.influencial_table().'`'),
    'also' => query2array('SELECT album_id, collection_id FROM `'.influencial_table().'_also`'));
}

function influencial_comment_import($params, &$service)
{
  if (!influencial_date_ok($params['date'])) return new PwgError(400, 'date');
  $found = query2array('SELECT id FROM '.COMMENTS_TABLE." WHERE website_url = '".$params['source']."'");
  if (count($found)) return array('id' => (int)$found[0]['id'], 'new' => false);
  pwg_query('INSERT INTO '.COMMENTS_TABLE." (image_id, date, author, anonymous_id, website_url, content, validated, validation_date) VALUES (".
    (int)$params['image_id'].", '".$params['date']."', '".$params['author']."', '', '".$params['source']."', '".$params['content']."', 'true', '".$params['date']."')");
  return array('id' => (int)pwg_db_insert_id(), 'new' => true);
}

function influencial_visible_images()
{
  global $user;
  $forbidden = empty($user['forbidden_categories']) ? '0' : $user['forbidden_categories'];
  return 'i.level <= '.(int)$user['level'].' AND i.id IN (SELECT image_id FROM '.IMAGE_CATEGORY_TABLE.' WHERE category_id NOT IN ('.$forbidden.'))';
}

function influencial_site_photos($params, &$service)
{
  if (is_a_guest()) return new PwgError(401, 'Access denied');
  // 时区用子查询取：一张图可能对着两个 Flickr 编号（同一个文件传过两次），连表会出两行。
  $result = pwg_query('SELECT i.*, (SELECT m.taken_offset FROM `'.influencial_table()."` AS m WHERE m.kind = 'photo' AND m.piwigo_id = i.id LIMIT 1) AS taken_offset,".
    ' l.license FROM '.IMAGES_TABLE.' AS i LEFT JOIN `'.influencial_license_table().'` AS l ON l.image_id = i.id'.
    ' WHERE '.influencial_visible_images().
    ' ORDER BY i.id LIMIT '.max(1, min(1000, (int)$params['limit'])).' OFFSET '.max(0, (int)$params['offset']));
  $out = array();
  while ($row = pwg_db_fetch_assoc($result))
  {
    $sizes = array();
    foreach (DerivativeImage::get_all(new SrcImage($row)) as $type => $derivative)
    {
      $size = $derivative->get_size();
      $sizes[$type] = array('path' => preg_replace('#^.*?(i\.php\?/|upload/|_data/)#', '$1', $derivative->get_url()),
        'width' => (int)$size[0], 'height' => (int)$size[1]);
    }
    $web = influencial_web_video($row['id']);
    $tags = query2array('SELECT t.name FROM '.IMAGE_TAG_TABLE.' AS it JOIN '.TAGS_TABLE.' AS t ON t.id = it.tag_id WHERE it.image_id = '.
      (int)$row['id'].' ORDER BY t.name', null, 'name');
    $out[] = array('tags' => $tags, 'license' => $row['license'], 'id' => (int)$row['id'], 'media' => influencial_is_video($row['path']) ? 'video' : 'photo',
      'video' => is_file(PHPWG_ROOT_PATH.$web) ? $web : null, 'name' => (string)$row['name'], 'comment' => (string)$row['comment'],
      'date_creation' => $row['date_creation'], 'taken_offset' => $row['taken_offset'], 'date_available' => $row['date_available'], 'lastmodified' => $row['lastmodified'],
      'latitude' => $row['latitude'], 'longitude' => $row['longitude'], 'sizes' => $sizes);
  }
  return array('photos' => $out);
}

function influencial_site_albums($params, &$service)
{
  global $user;
  if (is_a_guest()) return new PwgError(401, 'Access denied');
  $forbidden = empty($user['forbidden_categories']) ? '0' : $user['forbidden_categories'];
  return array(
    'albums' => query2array('SELECT id, name, comment, id_uppercat, global_rank, representative_picture_id, a.created, a.hit FROM '.CATEGORIES_TABLE.
      ' LEFT JOIN `'.influencial_album_table().'` AS a ON a.category_id = id WHERE id NOT IN ('.$forbidden.')'),
    'members' => query2array('SELECT ic.category_id, ic.image_id FROM '.IMAGE_CATEGORY_TABLE.' AS ic JOIN '.IMAGES_TABLE.' AS i ON i.id = ic.image_id'.
      ' WHERE '.influencial_visible_images().' ORDER BY ic.category_id, ic.`rank`, i.date_available, i.id'),
    'comments' => query2array('SELECT c.id, c.image_id, c.date, c.author, c.content FROM '.COMMENTS_TABLE.' AS c JOIN '.IMAGES_TABLE.' AS i ON i.id = c.image_id'.
      " WHERE c.validated = 'true' AND ".influencial_visible_images().' ORDER BY c.date, c.id'),
    'also' => query2array('SELECT album_id, collection_id FROM `'.influencial_table().'_also`'),
  );
}

function influencial_site_exif($params, &$service)
{
  if (is_a_guest()) return new PwgError(401, 'Access denied');
  $result = pwg_query('SELECT i.id, i.path FROM '.IMAGES_TABLE.' AS i WHERE i.id IN ('.implode(',', array_map('intval', $params['image_id'])).
    ') AND '.influencial_visible_images());
  $keys = array('Make', 'Model', 'UndefinedTag:0xA434', 'FocalLength', 'FNumber', 'ExposureTime', 'ISOSpeedRatings',
    'FocalLengthIn35mmFilm', 'ExposureBiasValue', 'ExposureProgram', 'MeteringMode', 'WhiteBalance', 'Flash');
  $out = array();
  while ($row = pwg_db_fetch_assoc($result))
  {
    $exif = @exif_read_data(PHPWG_ROOT_PATH.$row['path']);
    $tags = array();
    foreach ($keys as $k)
    {
      if (!isset($exif[$k])) continue;
      $v = is_array($exif[$k]) ? implode(' ', $exif[$k]) : (string)$exif[$k];
      $tags[$k] = mb_convert_encoding(trim($v, " \0"), 'UTF-8', 'UTF-8');
    }
    $from = query2array('SELECT flickr_id FROM `'.influencial_table()."` WHERE kind = 'photo' AND piwigo_id = ".(int)$row['id']);
    $out[] = array('id' => (int)$row['id'], 'tags' => (object)$tags, 'flickr_id' => count($from) ? $from[0]['flickr_id'] : null);
  }
  return array('images' => $out);
}

function influencial_is_video($path)
{
  return in_array(strtolower(get_extension($path)), array('mp4', 'mov', 'avi'));
}

// 网页版是转码出来的，放缓存目录 _data 下（不进备份，丢了从原件重转）。
function influencial_web_video($image_id)
{
  return '_data/influencial_video/'.(int)$image_id.'.mp4';
}

function influencial_video_put($params, &$service)
{
  $rows = query2array('SELECT id, path, representative_ext FROM '.IMAGES_TABLE.' WHERE id = '.(int)$params['image_id']);
  if (!count($rows) or !influencial_is_video($rows[0]['path'])) return new PwgError(404, 'not a video');
  if (!isset($_FILES['file']) or 0 != $_FILES['file']['error']) return new PwgError(400, 'file');
  $row = $rows[0];
  if ('web' == $params['kind'])
  {
    $target = PHPWG_ROOT_PATH.influencial_web_video($row['id']);
    if (!is_dir(dirname($target))) mkdir(dirname($target), 0755, true);
    $part = $target.'.part';
    if (0 == (int)$params['chunk'] and is_file($part)) unlink($part);
    file_put_contents($part, file_get_contents($_FILES['file']['tmp_name']), FILE_APPEND);
    if ((int)$params['chunk'] + 1 < (int)$params['chunks']) return array('done' => false);
    rename($part, $target);
    return array('done' => true, 'bytes' => filesize($target));
  }
  if ('poster' != $params['kind']) return new PwgError(400, 'kind');
  $size = getimagesize($_FILES['file']['tmp_name']);
  if (!$size or IMAGETYPE_JPEG != $size[2]) return new PwgError(400, 'poster must be a JPEG');
  $poster = PHPWG_ROOT_PATH.dirname($row['path']).'/pwg_representative/'.pathinfo($row['path'], PATHINFO_FILENAME).'.jpg';
  if (!is_dir(dirname($poster))) mkdir(dirname($poster), 0755, true);
  move_uploaded_file($_FILES['file']['tmp_name'], $poster);
  pwg_query('UPDATE '.IMAGES_TABLE." SET representative_ext = 'jpg', rotation = 0, width = ".(int)$size[0].', height = '.(int)$size[1].
    ' WHERE id = '.(int)$row['id']);
  include_once(PHPWG_ROOT_PATH.'admin/include/functions.php');
  delete_element_derivatives(array('path' => $row['path'], 'representative_ext' => 'jpg'));
  return array('done' => true);
}
