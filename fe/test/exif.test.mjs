// 照片页的照片参数：Flickr 的 EXIF 原样文本换成人看的中文，有多少给多少，认不出的原样给
import { photoParams } from '../src/lib/exif.ts';

let fails = 0;
const ok = (cond, msg) => { console.log(`${cond ? 'PASS' : 'FAIL'} ${msg}`); if (!cond) fails++; };
const show = (ps) => ps.map((p) => `${p.label}=${p.value}`).join(' | ');

const full = { camera: 'Canon EOS 5D Mark II', tags: {
  Make: 'Canon', Model: 'Canon EOS 5D Mark II', LensModel: 'EF24-105mm f/4L IS USM', FocalLength: '50.0 mm', FocalLengthIn35mmFormat: '50 mm',
  FNumber: '4.0', ExposureTime: '1/250', ISO: '200', ExposureCompensation: '-1/3', ExposureProgram: 'Aperture-priority AE',
  MeteringMode: 'Multi-segment', WhiteBalance: 'Auto', Flash: 'Off, Did not fire' } };
const loc = { latitude: 31.198, longitude: 121.437, accuracy: 16, neighbourhood: 'Xujiahui', locality: 'Shanghai', region: 'Shanghai', country: 'China' };
let ps = photoParams(full, loc);
ok(show(ps) === '相机=Canon EOS 5D Mark II | 镜头=EF24-105mm f/4L IS USM | 焦距=50 mm | 光圈=f/4 | 快门=1/250 秒 | ISO=200 | 曝光补偿=-1/3 EV'
   + ' | 拍摄模式=光圈优先 | 测光=评价测光 | 白平衡=自动 | 闪光灯=未闪光 | 地点=Xujiahui, Shanghai, China', 'everything, in order, readable: ' + show(ps));

ok(photoParams(null, null).length === 0 && photoParams({ camera: '', tags: {} }, null).length === 0, 'nothing -> empty (block hidden)');
ps = photoParams({ camera: '', tags: { Make: 'NIKON CORPORATION', Model: 'NIKON D700', FNumber: '2.8' } }, null);
ok(show(ps) === '相机=NIKON D700 | 光圈=f/2.8', 'only what is there; make not repeated when the model has it: ' + show(ps));
ps = photoParams({ camera: '', tags: { Make: 'Apple', Model: 'iPhone 12 Pro', FocalLength: '4.2 mm', FocalLengthIn35mmFormat: '26 mm',
  ExposureTime: '0.004', ExposureCompensation: '0', Flash: 'Auto, Fired', ExposureProgram: 'Program AE', MeteringMode: 'Spot', WhiteBalance: 'Daylight' } }, null);
ok(show(ps) === '相机=Apple iPhone 12 Pro | 焦距=4.2 mm（等效 26 mm） | 快门=1/250 秒 | 曝光补偿=0 EV | 拍摄模式=程序自动 | 测光=点测光 | 白平衡=日光 | 闪光灯=自动，已闪光',
   'phone: 35mm equivalent, decimal shutter as 1/x, zero compensation, auto flash fired: ' + show(ps));
ps = photoParams({ camera: '', tags: { ExposureTime: '2.5', MeteringMode: 'Unknown', WhiteBalance: 'Underwater', Flash: 'No flash function', LensModel: '0.0 mm f/0.0', ExposureProgram: 'Not Defined' } }, null);
ok(show(ps) === '快门=2.5 秒 | 白平衡=Underwater', 'long exposure in seconds; unknown/none dropped; unrecognized value kept as is: ' + show(ps));
ok(show(photoParams(null, { latitude: 31.19812, longitude: 121.43701, accuracy: 6 })) === '地点=31.1981, 121.4370', 'no place names -> coordinates');
process.exit(fails ? 1 : 0);
