// 照片页的「照片参数」（所有者要的）：把 ognb 存的 Flickr 拍摄参数和地点换成人看的中文，有多少给多少，一样都没有就是空列表
// （页面上整块不显示）。挑的是相机普遍会记的那些：相机、镜头、焦距、光圈、快门、ISO、曝光补偿、拍摄模式、测光、白平衡、闪光灯，
// 再加地点。Flickr 给的是 ExifTool 的英文写法（如 Aperture-priority AE），认得的换成中文，认不出的原样给，不丢。
import type { FlickrExif, FlickrLocation } from './ognb';
import zh from '../i18n/lang/zh-cn.mjs';
import type { Translate } from '../i18n/index';

// 不给取文字的函数就出中文（测试用）。
const zhText: Translate = (key, vars) => {
  const s = (zh as Record<string, string>)[key] ?? key;
  return vars ? s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m)) : s;
};

export interface PhotoParam {
  label: string;
  value: string;
}

// 「没有」的几种写法：空的、一串横线、Unknown、Other、n/a。
const BLANK = /^(?:-*|unknown|other|n\/a|none|not defined)$/i;

// ExifTool 的写法 → 文字键。
const PROGRAM: Record<string, string> = {
  'manual': 'exif.program.manual',
  'program ae': 'exif.program.auto',
  'aperture-priority ae': 'exif.program.aperture',
  'shutter speed priority ae': 'exif.program.shutter',
  'creative (slow speed)': 'exif.program.creative',
  'action (high speed)': 'exif.program.action',
  'portrait': 'exif.program.portrait',
  'landscape': 'exif.program.landscape',
  'bulb': 'exif.program.bulb',
};

const METERING: Record<string, string> = {
  'average': 'exif.metering.average',
  'center-weighted average': 'exif.metering.center',
  'spot': 'exif.metering.spot',
  'multi-spot': 'exif.metering.multiSpot',
  'multi-segment': 'exif.metering.evaluative',
  'pattern': 'exif.metering.evaluative',
  'partial': 'exif.metering.partial',
};

const WHITE_BALANCE: Record<string, string> = {
  'auto': 'exif.wb.auto',
  'manual': 'exif.wb.manual',
  'daylight': 'exif.wb.daylight',
  'cloudy': 'exif.wb.cloudy',
  'shade': 'exif.wb.shade',
  'tungsten': 'exif.wb.tungsten',
  'incandescent': 'exif.wb.tungsten',
  'fluorescent': 'exif.wb.fluorescent',
  'flash': 'exif.wb.flash',
  'kelvin': 'exif.wb.kelvin',
  'custom': 'exif.wb.custom',
};

function pick(exif: FlickrExif, ...tags: string[]): string {
  for (const tag of tags) {
    const v = exif.tags[tag]?.trim();
    if (v && !BLANK.test(v)) return v;
  }
  return '';
}

// 数字去掉多余的 0：4.0 → 4，2.80 → 2.8。
const num = (n: number) => String(Number(n.toFixed(2)));
const firstNumber = (s: string) => {
  const m = /-?\d+(?:\.\d+)?/.exec(s);
  return m ? Number(m[0]) : NaN;
};

function camera(exif: FlickrExif): string {
  if (exif.camera.trim()) return exif.camera.trim();
  const make = pick(exif, 'Make');
  const model = pick(exif, 'Model');
  // 型号里多半已经带着厂商（Canon / Canon EOS 5D），不重复。
  if (!make || model.toLowerCase().includes(make.split(/\s+/)[0].toLowerCase())) return model;
  return model ? `${make} ${model}` : make;
}

function lens(exif: FlickrExif): string {
  const v = pick(exif, 'LensModel', 'Lens', 'LensID');
  // 没装镜头信息的机身会写 0.0 mm f/0.0 这类。
  return /^0(?:\.0)?\s*mm\b/.test(v) ? '' : v;
}

function focal(exif: FlickrExif, t: Translate): string {
  const f = firstNumber(pick(exif, 'FocalLength'));
  if (!(f > 0)) return '';
  const eq = firstNumber(pick(exif, 'FocalLengthIn35mmFormat'));
  return eq > 0 && Math.abs(eq - f) >= 1 ? t('exif.focalEq', { f: num(f), eq: num(eq) }) : `${num(f)} mm`;
}

function aperture(exif: FlickrExif): string {
  const f = firstNumber(pick(exif, 'FNumber', 'ApertureValue'));
  return f > 0 ? `f/${num(f)}` : '';
}

// 快门：1/250 原样加「秒」；小数小于 0.3 秒的换成 1/x（0.004 → 1/250），长的写秒数。
function shutter(exif: FlickrExif, t: Translate): string {
  const v = pick(exif, 'ExposureTime', 'ShutterSpeedValue');
  if (!v) return '';
  if (/^\d+\/\d+$/.test(v)) return t('exif.seconds', { v });
  const secs = firstNumber(v);
  if (!(secs > 0)) return '';
  return t('exif.seconds', { v: secs < 0.3 ? `1/${Math.round(1 / secs)}` : num(secs) });
}

function iso(exif: FlickrExif): string {
  const n = firstNumber(pick(exif, 'ISO', 'ISOSpeedRatings'));
  return n > 0 ? String(n) : '';
}

function compensation(exif: FlickrExif): string {
  const v = pick(exif, 'ExposureCompensation');
  if (!v) return '';
  return /^[+-]?0(?:\.0+)?$/.test(v) ? '0 EV' : `${v.replace(/\s*EV$/i, '')} EV`;
}

// 认得的写法换成界面语言，认不出的原样给。
function mapped(table: Record<string, string>, v: string, t: Translate): string {
  if (!v) return '';
  const key = table[v.toLowerCase()];
  return key ? t(key) : v;
}

// 闪光灯：ExifTool 写的是「Off, Did not fire」「Auto, Fired」这类；机身没有闪光灯的不写。
function flash(exif: FlickrExif, t: Translate): string {
  const v = pick(exif, 'Flash');
  if (!v || /no flash function/i.test(v)) return '';
  if (/did not fire|^no flash|^off\b/i.test(v)) return t('exif.flashOff');
  if (/fired/i.test(v)) return t(/^auto/i.test(v) ? 'exif.flashAuto' : 'exif.flashFired');
  return v;
}

// 地点：从小到大，街区、城市、县、省、国家（Flickr 给的英文名），挨着重名的只留一个；没有地名就写经纬度。
function place(loc: FlickrLocation): string {
  const names: string[] = [];
  for (const n of [loc.neighbourhood, loc.locality, loc.county, loc.region, loc.country]) {
    if (n && n.toLowerCase() !== names.at(-1)?.toLowerCase()) names.push(n);
  }
  return names.length ? names.join(', ') : `${loc.latitude.toFixed(4)}, ${loc.longitude.toFixed(4)}`;
}

export function photoParams(exif: FlickrExif | null | undefined, location: FlickrLocation | null | undefined, t: Translate = zhText): PhotoParam[] {
  const out: PhotoParam[] = [];
  const add = (label: string, value: string) => { if (value) out.push({ label, value }); };
  if (exif) {
    add(t('exif.camera'), camera(exif));
    add(t('exif.lens'), lens(exif));
    add(t('exif.focal'), focal(exif, t));
    add(t('exif.aperture'), aperture(exif));
    add(t('exif.shutter'), shutter(exif, t));
    add('ISO', iso(exif));
    add(t('exif.compensation'), compensation(exif));
    add(t('exif.program'), mapped(PROGRAM, pick(exif, 'ExposureProgram'), t));
    add(t('exif.metering'), mapped(METERING, pick(exif, 'MeteringMode'), t));
    add(t('exif.whiteBalance'), mapped(WHITE_BALANCE, pick(exif, 'WhiteBalance'), t));
    add(t('exif.flash'), flash(exif, t));
  }
  if (location) add(t('exif.location'), place(location));
  return out;
}
