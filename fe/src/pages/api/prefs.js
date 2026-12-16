// 这里必须用 import，不能写成 export { handlePrefs } from '…'：重导出只转发给"导入这个文件的人"，
// 不会在本文件内部创建本地绑定，下面 POST() 里的 handlePrefs 会是未定义引用——运行时 ReferenceError，
// Workers 接住后表现为空 body 的 500，构建时不报错。
import { handlePrefs } from '../../../../../ccs/mjs/runtime/prefs.mjs';

export async function POST({ request }) {
  return handlePrefs(request);
}
