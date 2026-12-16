// 照片页的「拍摄地点」去哪张地图：必应（cn.bing.com，大陆访客打得开、境外地点也有图；境外访问它会自己跳到 www.bing.com）。
// 照片记的是 GPS 坐标（WGS-84），必应在中国大陆境内用的是偏移过的底图（GCJ-02），境内的点不换算会差出几百米。

// 大陆的粗略轮廓（纬度, 经度）：只用来决定要不要换算，边境和海岸线上不求精确；台湾在轮廓外，香港、澳门另外挖掉。
const MAINLAND: [number, number][] = [
  [53.5, 123.3], [49.0, 117.8], [47.0, 119.9], [45.0, 112.0], [42.5, 107.0], [42.8, 96.0], [45.0, 90.9], [49.2, 87.8], [45.0, 82.5],
  [40.5, 73.8], [35.5, 78.0], [30.0, 81.0], [27.8, 88.0], [28.0, 97.0], [24.0, 97.8], [21.2, 101.2], [22.5, 105.0], [21.5, 108.0],
  [18.1, 108.6], [18.1, 110.5], [20.1, 111.0], [22.0, 113.0], [22.5, 114.6], [23.4, 117.3], [26.0, 120.2], [28.0, 121.8],
  [31.0, 122.5], [34.5, 120.5], [37.4, 122.8], [39.0, 122.5], [39.8, 124.2], [42.0, 128.0], [42.4, 130.6], [45.0, 131.2],
  [48.4, 135.0], [47.7, 131.0], [50.2, 127.5],
];
// [南, 北, 西, 东]
const NOT_SHIFTED: [number, number, number, number][] = [
  [22.15, 22.56, 113.83, 114.45], // 香港
  [22.10, 22.215, 113.52, 113.60], // 澳门
];

export function inMainlandMap(lat: number, lon: number): boolean {
  if (NOT_SHIFTED.some(([s, n, w, e]) => lat >= s && lat <= n && lon >= w && lon <= e)) return false;
  let inside = false;
  for (let i = 0, j = MAINLAND.length - 1; i < MAINLAND.length; j = i++) {
    const [ay, ax] = MAINLAND[i];
    const [by, bx] = MAINLAND[j];
    if ((ay > lat) !== (by > lat) && lon < ((bx - ax) * (lat - ay)) / (by - ay) + ax) inside = !inside;
  }
  return inside;
}

// WGS-84 → GCJ-02（公开通用的换算公式）。
export function toGcj02(lat: number, lon: number): [number, number] {
  const a = 6378245;
  const ee = 0.00669342162296594323;
  const x = lon - 105;
  const y = lat - 35;
  const wave = (v: number, p: number) => (20 * Math.sin((v * Math.PI) / p) + 40 * Math.sin((v * Math.PI) / (p * 3))) * 2 / 3;
  const common = (20 * Math.sin(6 * x * Math.PI) + 20 * Math.sin(2 * x * Math.PI)) * 2 / 3;
  const dy = -100 + 2 * x + 3 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * Math.sqrt(Math.abs(x))
    + common + wave(y, 1) + (160 * Math.sin((y / 12) * Math.PI) + 320 * Math.sin((y * Math.PI) / 30)) * 2 / 3;
  const dx = 300 + x + 2 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * Math.sqrt(Math.abs(x))
    + common + wave(x, 1) + (150 * Math.sin((x / 12) * Math.PI) + 300 * Math.sin((x / 30) * Math.PI)) * 2 / 3;
  const rad = (lat * Math.PI) / 180;
  const m = 1 - ee * Math.sin(rad) ** 2;
  return [
    lat + (dy * 180) / (((a * (1 - ee)) / (m * Math.sqrt(m))) * Math.PI),
    lon + (dx * 180) / ((a / Math.sqrt(m)) * Math.cos(rad) * Math.PI),
  ];
}

export function mapUrl(lat: number, lon: number): string {
  const [y, x] = (inMainlandMap(lat, lon) ? toGcj02(lat, lon) : [lat, lon]).map((v) => Number(v.toFixed(6)));
  return `https://cn.bing.com/maps?cp=${y}~${x}&lvl=16&sp=point.${y}_${x}_`;
}
