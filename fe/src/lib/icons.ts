// 全站图标：都用现成图标库的，访客的浏览器从 jsDelivr 按固定版本取（大陆访客走镜像，./cdn.ts），仓库里不放图形路径（所有者要的）。
// 升版本只改这里；换图标先到对应的包里确认文件名。
import { jsdelivrHost } from './cdn';

const SETS = {
  lucide: 'lucide-static@1.88.0/icons', // 线条图标（ISC）
  fill: '@phosphor-icons/core@2.1.1/assets/fill', // 实心图形（MIT），文件名以 -fill 结尾
  brand: 'simple-icons@16.40.0/icons', // 平台标志（CC0）
  codex: '@wikimedia/codex-icons@2.8.0/dist/images', // MediaWiki 的标志（维基媒体自己的图标包）
  mdi: '@mdi/svg@7.4.47/svg', // 实心图形（Apache 2.0）：合集的单层、多层相片夹只有它成对
} as const;

export type IconName = `${keyof typeof SETS}:${string}`;

export function iconUrl(cf: { country?: unknown } | undefined, name: IconName): string {
  const [set, file] = name.split(':') as [keyof typeof SETS, string];
  return `https://${jsdelivrHost(cf)}/npm/${SETS[set]}/${file}.svg`;
}
