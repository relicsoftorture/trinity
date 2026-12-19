Fixtures for the source parsers.

- `danbooru_*`, `yandere_*`: trimmed from real responses (captured 2026-12).
- Everything else (Wallhaven, TBIB/Xbooru XML, DeviantArt, Tumblr, Reddit, Bluesky, Pixiv
  popular preview) is written from each site's documented response format, because those
  hosts weren't reachable from the build environment. Replace with captured responses when
  available (the in-app "Test sites" button confirms the live format).


## Documentation-derived fixtures (not captured from live servers)

`derpibooru_search.json`, `openverse_images.json`, `brave_images.json`, `flickr_search.json`, `flickr_fail.json`,
`mastodon_tag.json`, `lemmy_search.json`, `aibooru_posts.json` were written from each provider's *published API
documentation* (field names and structure), because the machine that wrote them could not reach those hosts.
They prove the parsers handle the documented shape, rating/NSFW/deleted-post rules and error bodies; they do NOT prove
the live APIs still answer that way. Run Settings > Test sites against the real services to check that.
