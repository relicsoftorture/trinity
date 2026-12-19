# New sources (all off by default, all "beta")

Every source below was written from the service's **published API documentation**. The machine that built
them could not reach any of these services, so none has been run against the live API. Each one is covered by
offline fixtures built from the documented response shape (see `tests/fixtures/README.md`). Use
**Settings → Test sites** to confirm each one from your own network before relying on it.

All of them share one code path for filtering, ranking, de-duplication and the safety rules (SFW-only unless
the board itself rates posts), are switched on and off independently, keep their own rate limits and
back-off, and show attribution (artist / licence / link to the original post).

| Source | Endpoint used | Auth | Paging | Notes |
|---|---|---|---|---|
| Derpibooru | `GET /api/v1/json/search/images?q=` ([docs](https://derpibooru.org/pages/api)) | none (key optional, for your own filters) | `page`, 50 per page; `sf=score&sd=desc` when best-first | Rating comes from the `safe/suggestive/questionable/explicit` tags, strictest kept. Deleted/hidden images skipped. `artist:`/`oc:`/`character:` namespaces mapped. Board tag names are checked against the board's own tag search before use. |
| Furbooru | same Philomena API | none | same | Same adapter. |
| AIBooru | Danbooru-compatible `posts.json` ([docs](https://aibooru.online/wiki_pages/help:api)) | none (your Danbooru key is **never** sent here) | `page` | Everything on it is AI art, so "No AI" shows nothing from it. |
| Openverse | `GET /v1/images/` ([docs](https://api.openverse.org/v1/)) | none (client id/secret optional, raises limits) | `page`, `page_size` | Openly licensed (CC / public domain) pictures; the licence (with its URL) and creator are kept and shown. Mature results skipped. The grid/preview is Openverse's own thumbnail; `file_url` is the real full-size image **only** if it is `https`, has no credentials/odd port and its host is one Trinity already trusts (e.g. Wikimedia, Flickr's CDN). Otherwise the result is marked *preview only* (`full_res: false`, empty `file_url`) and links to the page; a thumbnail is never reported as the original. "No derivatives" licences can't be used as Generate references. |
| Brave Image Search | `GET /res/v1/images/search` ([docs](https://api-dashboard.search.brave.com/app/documentation/image-search/get-started)) | API key (`X-Subscription-Token`) | one page per search | `safesearch=strict`. Needs a key (free tier exists). Thumbnails (Brave's own host) are kept separate from the original `properties.url`, which follows the same trust rule as Openverse. Width/height are the original's, or 0: a thumbnail's size is never reported as the picture's. Licence is *not stated* for web results. IDs are a SHA-1 of the image/page URL (stable between runs). |
| Flickr | `flickr.photos.search` ([docs](https://www.flickr.com/services/api/flickr.photos.search.html)) | API key | `page` | Safe search on. Photo site: real pictures are left out of anime searches (below). |
| Mastodon | `GET /api/v1/timelines/tag/<tag>` ([docs](https://docs.joinmastodon.org/methods/timelines/#tag)) | none on most servers (token optional) | `max_id` | Server is a setting (default `mastodon.social`). Posts marked sensitive skipped; only image attachments. Hashtags can't contain spaces: one or two words become one tag (`mimi typh` → `#mimityph`); a longer description uses its longest word as the tag plus up to three more as `any[]` alternatives, never the whole sentence. |
| Lemmy | `GET /api/v3/search` ([docs](https://join-lemmy.org/api/)) | none | `page` | Server is a setting (default `lemmy.world`). NSFW posts/communities skipped; link posts that aren't images skipped. |

## Rules that apply to all of them

- **General web sources do not dominate anime searches.** Openverse, Brave, Flickr and Lemmy are skipped for
  character / series searches unless you switch them on yourself in that search (a note says so).
- **SSRF protection is unchanged.** Pictures load only from a fixed list of image hosts. Servers you configure
  (Mastodon, Lemmy, custom boards) add their media host at run time only if it is a public DNS name (no IP
  addresses, `localhost`, `.local`, private ranges), and every hop is re-checked to resolve to a public address.
- **Custom boards** (Settings, advanced): a JSON list of `{key, name, family, url}` with family `danbooru`,
  `moebooru`, `gelbooru` or `philomena`. Only public https sites; built-in sources can't be replaced.
- Keys live in the encrypted vault ([VAULT.md](VAULT.md)).

## Deliberately not added

- **CubFur** and similar cub-themed boards: their content conflicts with the rule that nothing sexualising
  minors is ever shown or searchable.
- Boards that forbid automated access or sit behind a Cloudflare challenge (anime-pictures.net etc.): not scraped.
- X/Twitter: no public search API.
