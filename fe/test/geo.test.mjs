// 照片页「拍摄地点」的地图地址（src/lib/geo.ts）。跑：node --experimental-strip-types test/geo.test.mjs
import { readFileSync, existsSync } from 'node:fs';
import { inMainlandMap, toGcj02, mapUrl } from '../src/lib/geo.ts';

let failed = 0;
const ok = (cond, name) => { if (!cond) { failed++; console.error('FAIL', name); } };

for (const [name, lat, lon] of [['上海', 31.2366, 121.4696], ['浦东机场', 31.15, 121.81], ['南京', 32.06, 118.79], ['大连', 38.91, 121.61],
  ['威海', 37.51, 122.12], ['北京', 39.9, 116.4], ['深圳', 22.65, 114.06], ['三亚', 18.25, 109.5], ['乌鲁木齐', 43.8, 87.6]]) ok(inMainlandMap(lat, lon), `境内 ${name}`);
for (const [name, lat, lon] of [['西雅图', 47.61, -122.34], ['新加坡', 1.28, 103.84], ['香港', 22.3, 114.17], ['澳门', 22.19, 113.55],
  ['台北', 25.04, 121.56], ['首尔', 37.57, 126.98], ['东京', 35.68, 139.76], ['河内', 21.03, 105.85]]) ok(!inMainlandMap(lat, lon), `境外 ${name}`);

// 东方明珠：GPS 坐标换算后是国内地图上的位置。
const [y, x] = toGcj02(31.2417, 121.4953);
ok(Math.abs(y - 31.2397) < 0.0002 && Math.abs(x - 121.4997) < 0.0002, `换算 ${y},${x}`);
ok(mapUrl(31.2417, 121.4953).startsWith('https://cn.bing.com/maps?cp=31.2397'), '境内的地址用换算后的坐标');
ok(mapUrl(47.609204, -122.34081) === 'https://cn.bing.com/maps?cp=47.609204~-122.34081&lvl=16&sp=point.47.609204_-122.34081_', '境外的地址原样');

console.log(failed ? `${failed} failed` : 'geo ok');
process.exit(failed ? 1 : 0);
