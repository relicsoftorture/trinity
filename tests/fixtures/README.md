Fixtures for the source parsers.

- `danbooru_*`, `yandere_*`: trimmed from real responses (captured 2026-12).
- Everything else (Wallhaven, TBIB/Xbooru XML, DeviantArt, Tumblr, Reddit, Bluesky, Pixiv
  popular preview) is written from each site's documented response format, because those
  hosts weren't reachable from the build environment. Replace with captured responses when
  available (the in-app "Test sites" button confirms the live format).
