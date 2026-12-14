# influencial

*influencial = influencer + social.* Improved NeoDB: [NeoDB](https://github.com/neodb-social/neodb) **0.22.0** plus a few optional per-site settings.
This is not an official NeoDB release and is not affiliated with the NeoDB project.

With none of the settings below set, it behaves like upstream; the only visible difference is a "Source code" link.

## Settings

Environment variables, set the same way as NeoDB's own (`neodb.env`):

| Variable | Default | Meaning |
|---|---|---|
| `NEODB_SOURCE_CODE_URL` | this repository | "Source code" link in the footer and on the About page. If you modify the code further, point it at your own source (AGPL-3.0 section 13) |
| `NEODB_PROFILE_POST_DAYS` | `90` | How many days of posts others see on a profile; `0` means no limit |
| `NEODB_FOOTER_FILE` | empty | Path to a JSON file describing a custom footer, see below |
| `NEODB_CDN_BY_COUNTRY` | empty | jsDelivr host by visitor country, e.g. `CN=https://your-mirror,*=https://cdn.jsdelivr.net`. Also applies to Takahē pages and to site logo/icon URLs starting with `/jsdelivr/` |
| `NEODB_COUNTRY_HEADER` | `CF-IPCountry` | Request header carrying the visitor's country code |

## Custom footer

The file is re-read when it changes. Every key is optional. Any text can be a string or a `{"language": "text"}` object (falls back to `en`).

```json
{
  "icons": [{"url": "https://example.social/@you", "icon": "/jsdelivr/npm/lucide-static@1.88.0/icons/globe.svg", "label": "Mastodon"}],
  "links": [{"url": "https://example.com/blog", "label": {"en": "Blog", "zh-hans": "博客"}}],
  "default_links": false,
  "name": "My Site",
  "name_url": "https://example.com/",
  "suffix": "@{year}"
}
```

`default_links` keeps upstream's About / API / Apps links (default `true`). The "Source code" link and the site links configured in `/manage/` are always shown.

## Build

The official image `neodb/neodb:0.22.0` is built from <https://github.com/neodb-social/neodb/tree/0.22.0>. This repository adds four patches:

```sh
docker build -t influencial .
```

| File | Changes (2026-12-14) |
|---|---|
| `neodb-site-config.patch` | The settings above; the task queue also honours a password in `NEODB_REDIS_URL` (upstream drops it) |
| `neodb-douban-date.patch` | Reads the publication date from Douban book pages, which now label it 出版时间 instead of 出版年 (a fix proposed upstream) |
| `neodb-book-credits.patch` | Editor and reviewer credits for books ([proposed upstream](https://github.com/neodb-social/neodb/pull/2129)); adds catalog migration `0031` |
| `takahe-site-config.patch` | CDN selection by country for the bundled Takahē |

## License

NeoDB is licensed under [AGPL-3.0](LICENSE), and so are these modifications. The bundled Takahē code keeps its own license as stated upstream.
