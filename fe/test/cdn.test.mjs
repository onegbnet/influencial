// jsDelivr 的主机按访客在哪选：大陆走镜像、其余走 jsDelivr 本站（照 ccs/mjs/runtime/jsdelivr.mjs）；CSP 两个都放行
import { jsdelivrHost, JSDELIVR_ORIGINS } from '../src/lib/cdn.ts';

let fails = 0;
const ok = (cond, msg) => { console.log(`${cond ? 'PASS' : 'FAIL'} ${msg}`); if (!cond) fails++; };

ok(jsdelivrHost({ country: 'CN' }) === 'jsd.onmicrosoft.cn', 'mainland -> mirror');
ok(jsdelivrHost({ country: 'HK' }) === 'cdn.jsdelivr.net' && jsdelivrHost({ country: 'US' }) === 'cdn.jsdelivr.net', 'elsewhere (HK too) -> jsdelivr');
ok(jsdelivrHost(undefined) === 'cdn.jsdelivr.net', 'no cf (local dev) -> jsdelivr');
ok(JSDELIVR_ORIGINS === 'https://cdn.jsdelivr.net https://jsd.onmicrosoft.cn', 'CSP allows both hosts');
process.exit(fails ? 1 : 0);
