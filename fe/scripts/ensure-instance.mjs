// 还没有实例配置（instance/，不进这个仓库）就从示例拷一份，让本地开发和测试能直接跑。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const FE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const dir = path.join(FE, 'instance');
if (!fs.existsSync(dir)) {
  fs.cpSync(path.join(FE, 'instance.example'), dir, { recursive: true });
  console.log('instance/ 不存在，已从 instance.example/ 拷了一份');
}
