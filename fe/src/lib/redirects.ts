// 旧链接里的 Flickr 号 → Piwigo 的编号（导入时生成，be/scripts/piwigo_import.py 的 map）。查得到的跳过去，查不到的（视频、
// 导出之后新传的）照旧从 Flickr 显示。不公开的照片也在表里，跳过去后 ognb 不给，回 404。合集号见 piwigoCollectionId。
import map from '../../instance/flickr-piwigo.json';

export function piwigoId(kind: 'photos' | 'albums', id: string): string | null {
  const to = (map[kind] as Record<string, number>)[id];
  return to === undefined ? null : String(to);
}

// 旧的 Flickr 合集号：表里记的是「用户号-合集号」，只写后一段的也认。
export function piwigoCollectionId(id: string): string | null {
  const to = Object.entries(map.collections as Record<string, number>).find(([k]) => k === id || k.split('-')[1] === id)?.[1];
  return to === undefined ? null : String(to);
}
