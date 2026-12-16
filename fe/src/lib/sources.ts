// 内容来源平台：标在卡片角上的小图标。图形是各图标库里的（lib/icons.ts），
// 颜色是平台的品牌色（取 Simple Icons 收录的值），只在鼠标悬停卡片时显示，平时跟着文字的灰色。
// 新接一个平台就在这里加一项。
// Wikipedia 的 Simple Icons 值是纯黑（#000000），换成 --ink。
// GitHub 的品牌色是近黑（#181717），深色模式下看不见，换成跟着明暗走的 --ink。
import type { IconName } from './icons';

export interface SourceInfo {
  label: string;
  color: string;
  icon: IconName;
}

export const SOURCES = {
  zhihu: {
    label: '知乎',
    color: '#0084FF',
    icon: 'brand:zhihu',
  },
  weibo: {
    label: '微博',
    color: '#E6162D',
    icon: 'brand:sinaweibo',
  },
  douban: {
    label: '豆瓣',
    color: '#2D963D',
    icon: 'brand:douban',
  },
  flickr: {
    label: 'Flickr',
    color: '#0063DC',
    icon: 'brand:flickr',
  },
  piwigo: {
    label: 'Piwigo',
    color: '#FF7700',
    icon: 'brand:piwigo',
  },
  instagram: {
    label: 'Instagram',
    color: '#FF0069',
    icon: 'brand:instagram',
  },
  wechat: {
    label: '微信公众号',
    color: '#07C160',
    icon: 'brand:wechat',
  },
  bilibili: {
    label: 'B站',
    color: '#00A1D6',
    icon: 'brand:bilibili',
  },
  youtube: {
    label: 'YouTube',
    color: '#FF0000',
    icon: 'brand:youtube',
  },
  github: {
    label: 'GitHub',
    color: 'var(--ink)',
    icon: 'brand:github',
  },
  wikipedia: {
    label: 'Wikipedia',
    color: 'var(--ink)',
    icon: 'brand:wikipedia',
  },
  wordpress: {
    label: 'WordPress',
    color: '#21759B',
    icon: 'brand:wordpress',
  },
  mediawiki: {
    label: '维基',
    color: '#FF0000',
    icon: 'codex:logo-MediaWiki',
  },
} satisfies Record<string, SourceInfo>;

export type Source = keyof typeof SOURCES;
