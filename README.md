# influencial

自建的联邦内容产品：从各个平台抓内容，按站点的规则选取，渲染成网站，以后发到联邦宇宙。
联邦层是另一个仓库 incarnial。数据格式见 [spec/README.md](spec/README.md)（草案）。

这个仓库里只有产品代码，不带任何一套安装自己的东西。

## 目录

| | |
|---|---|
| `fe/` | 网站前端（Astro，发到 Cloudflare Pages） |
| `be/` | 抓取和接口（Python，PostgreSQL），测试在 `be/test/` |
| `mail/` | 收站点邮件、转给 `be/` 的 Worker |
| `piwigo/plugins/ogn/` | 照片库 Piwigo 上要装的插件 |
| `spec/` | 数据格式 |

代码里的内部名字 `ogn`、`ognb`、`ognf` 还没改。

## 配置

装一套要填自己的三份（都不进这个仓库）：

| 文件 | 从哪份示例拷 | 改了怎么生效 |
|---|---|---|
| `fe/instance/` | `fe/instance.example/` | 重新构建、发布前端 |
| `be/app/config.json` | `be/app/config.example.json` | 推到容器就生效，不用重启 |
| `mail/wrangler.toml` | `mail/wrangler.example.toml` | 重新部署 Worker |

凭证不写在这些文件里。

## 依赖

前端引用同级目录的 [ccs](https://github.com/onegbnet/ccs)（`../ccs`），版本钉在 `fe/ccs-pin.json`。

```sh
cd fe && npm ci && npm run build
```

还没有写从零装一套的步骤。

## 测试

```sh
./test.sh
```

后端测试要连一个 PostgreSQL 测试库，连接信息见 `be/test/pgtest.py` 开头。

## 许可

还没定。
