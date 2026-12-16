import { defineConfig } from 'astro/config';
import cloudflare from '@astrojs/cloudflare';

// output: 'server' —— 首页要「每次打开随机」，只能在边缘现选，不能打包时定死。
// 详见 README「架构」一节。
export default defineConfig({
  output: 'server',
  adapter: cloudflare(),
});
