// 后台「凭据」一节：每样凭据的状态跟着用它的任务走，要所有者处理的状态优先；取法文字里 `…` 成代码、网址成链接、别的照原样转义
import { CREDENTIALS, credentialState, credentialText, isBadState } from '../src/lib/credentials.ts';

let fails = 0;
const ok = (cond, msg) => { console.log(`${cond ? 'PASS' : 'FAIL'} ${msg}`); if (!cond) fails++; };

const flickr = CREDENTIALS.find((c) => c.id === 'flickr-key');
ok(credentialState(flickr, { flickr: { state: 'ok' }, flickr_details: { state: 'ok' } }) === 'ok', 'all jobs ok -> ok');
ok(credentialState(flickr, { flickr: { state: 'error' }, flickr_details: { state: 'auth_invalid' } }) === 'auth_invalid', 'one job auth_invalid -> auth_invalid');
ok(credentialState(flickr, { flickr: { state: 'error' } }) === 'ok', 'plain error is not a credential problem');
ok(credentialState(flickr, {}) === null, 'never ran -> null');
ok(credentialState(flickr, { flickr: { state: 'off' }, flickr_details: { state: 'off' } }) === 'off' && !isBadState('off'), 'all jobs off -> off, not bad');
const bili = CREDENTIALS.find((c) => c.id === 'bilibili-cookie');
ok(credentialState(bili, { bilibili: { state: 'need_login' } }) === 'need_login' && isBadState('need_login'), 'need_login counts as bad');
ok(!isBadState('ok') && !isBadState(null), 'ok / null are not bad');

ok(credentialText('按 `F12`，看 <b>') === '按 <code>F12</code>，看 &lt;b&gt;', 'backticks -> code, html escaped');
ok(credentialText('打开 https://www.zhihu.com ，登录') === '打开 <a href="https://www.zhihu.com" target="_blank" rel="noopener noreferrer">https://www.zhihu.com</a> ，登录', 'url -> link');
ok(credentialText('点 `https://www.zhihu.com`') === '点 <code>https://www.zhihu.com</code>', 'url inside code stays code');
ok(new Set(CREDENTIALS.map((c) => c.id)).size === CREDENTIALS.length, 'ids unique');
ok(CREDENTIALS.every((c) => c.kind === 'paste' || c.kind === 'qr') && CREDENTIALS.find((c) => c.id === 'bilibili-cookie').kind === 'qr',
   'bilibili is QR login, the rest are pasted');
ok(bili.jobs.includes('bilibili_login'), 'bilibili credential state also follows the keepalive job');
const douban = CREDENTIALS.find((c) => c.id === 'douban-cookie');
ok(douban.kind === 'paste' && credentialState(douban, { douban: { state: 'error' }, douban_login: { state: 'need_login' } }) === 'need_login',
   'douban cookie is pasted, its state follows the keepalive job');
process.exit(fails ? 1 : 0);
