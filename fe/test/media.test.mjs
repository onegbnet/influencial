// 测 src/lib/media.ts：照片页、相册页、裸图按 id 格式认数据源，裸图的尺寸。用法（在 fe/ 下）：node --experimental-strip-types test/media.test.mjs
import { mediaSource, imageSizeParam, legacyImageFile, defaultImgSize, FLICKR_IMG_SIZES } from '../src/lib/media.ts';
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };

ok(mediaSource('28555425677') === 'flickr' && mediaSource('72157718651503906') === 'flickr', 'digits -> flickr (photo and album ids)');
ok(mediaSource('1') === 'piwigo' && mediaSource('16777215') === 'piwigo' && mediaSource('126182941') === 'flickr', 'up to 8 digits -> piwigo, 9 and more -> flickr');
ok(mediaSource('0') === null && mediaSource('007') === null, 'no leading zero');
ok(mediaSource('CxYz_12-AbC') === 'instagram' && mediaSource('B3k9QwErTyU') === 'instagram', '10-14 char shortcode -> instagram');
for (const id of ['', 'abc', 'flickr', 'douban', '12a', '1'.repeat(21), 'a1b2c3d4-0000-4000-8000-0123456789a', '../1', 'Kvm2ct', 'x'.repeat(15)]) {
  ok(mediaSource(id) === null, `unknown format -> null: ${JSON.stringify(id)}`);
}

ok(FLICKR_IMG_SIZES.map((s) => s.key).join(' ') === 'sq t s n w m z c l h k', 'sizes up to k, small to large');
ok(imageSizeParam('k') === 'k' && imageSizeParam('large-2048') === 'k' && imageSizeParam('m') === 'm' && imageSizeParam('medium') === 'm'
   && imageSizeParam('s') === 's' && imageSizeParam('small') === 's' && imageSizeParam('sq') === 'sq' && imageSizeParam('square') === 'sq', 'abbreviation or full name');
ok(imageSizeParam('1024') === 'l' && imageSizeParam('b') === 'l' && imageSizeParam('Large') === 'l' && imageSizeParam('640') === 'z' && imageSizeParam('150') === 'sq'
   && imageSizeParam('Large%20Square') === 'sq' && imageSizeParam('s320') === 'n' && imageSizeParam('m640') === 'z' && imageSizeParam('m1600') === 'h' && imageSizeParam('m2048') === 'k' && imageSizeParam('Medium 800') === 'c' && imageSizeParam('2048') === 'k', 'old site aliases');
for (const p of ['original', 'o', '3k', '4096']) ok(imageSizeParam(p) === 'max', `original and 3k+ -> largest we serve: ${p}`);
for (const p of ['f', 'xl', '999', '']) ok(imageSizeParam(p) === null, `not an image size: ${JSON.stringify(p)}`);
const lf = (f) => JSON.stringify(legacyImageFile('65535', f));
ok(lf('48645429576_72d3ff87d8_b.jpg') === '{"id":"48645429576","size":"l"}' && lf('1_abc.jpg') === '{"id":"1","size":"m"}'
   && lf('1_abc_m.jpg') === '{"id":"1","size":"s"}' && lf('1_abc_s.jpg') === '{"id":"1","size":"sq"}' && lf('1_abc_o.jpg') === '{"id":"1","size":"max"}', 'old image proxy file -> id and size');
ok(legacyImageFile('x', '1_abc.jpg') === null && legacyImageFile('1', 'large') === null && legacyImageFile('1', 'a_b.jpg') === null, 'not an old proxy file');
ok(defaultImgSize(() => true) === 'l' && defaultImgSize((s) => ['m', 'z', 'k'].includes(s)) === 'z' && defaultImgSize(() => false) === null,
   'default = l, or the largest the photo has below it (h and k never the default)');
process.exit(fails ? 1 : 0);
