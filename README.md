# PUPPYTRINITY

Search the big anime/art image boards by describing what you want, hide AI-generated art, and find where any image came from. One feed, every site, best first.

## Download
Get **[download/PUPPYTRINITY.zip](download/PUPPYTRINITY.zip)** (click it, then the download button), unzip, and run **PUPPYTRINITY.exe**. `download/SHA256.txt` has the exe's checksum. Every update replaces this zip.

**Updating:** unzip the new version anywhere and run it. You don't need to re-enter anything. Your keys, site choices, blacklist, favourites, follows and "For you" taste are kept in your user profile (`%APPDATA%\PUPPYTRINITY`), not in the app's folder, so every copy of the app on this PC uses them:
- **First start after this change:** the app copies them over once from the most recent earlier copy it finds. It looks in its own folder, in the folders next to it, and in Downloads, Desktop and Documents. The old copy is left untouched, and the console says where they came from.
- **Moving to another PC / after reinstalling Windows:** your keys can live in an encrypted vault with a backup you keep on another drive: see [Keys vault](#keys-vault-and-profile-folder). Without a vault, copy `%APPDATA%\PUPPYTRINITY` across; `settings.json` then holds your keys in plain text, so treat it like a password.
- **Not moved:** saved images stay in the `PUPPYTRINITY` folder next to the exe you saved them with.

**Coming from ArtFinder?** That's this app's old name. Put PUPPYTRINITY.exe in the same folder as the old ArtFinder.exe and run it:
- Your `ArtFinder` folder (favourites, boards, follows, settings, saved images) is renamed to `PUPPYTRINITY` and kept.
- Its private Python environment is rebuilt once, quickly, from the local download cache.
- If the old app is still running, the folder can't be renamed. The new one then simply keeps using the `ArtFinder` folder.
- Optional extras (Strict No-AI detector, Similar look) need one click on **Install** again in Settings; their large downloads are reused.

## Use it
1. Put **PUPPYTRINITY.exe** in a folder (e.g. `D:\PUPPYTRINITY`) and double-click it. Windows SmartScreen will warn that it's unsigned: click **More info → Run anyway**.
2. **The first run** sets itself up: it downloads a private copy of Python, installs the required libraries, and verifies the app's imports before starting. Nothing is installed into your system Python. On later launches it checks the runtime again and automatically repairs missing or damaged required packages. See [the complete dependency inventory](DEPENDENCIES.md) for core and optional feature requirements. The current Windows build opens your default browser; WebView2 is not required by that launch path.
3. Keep the console window open while you use the app. Closing it quits.

## Search
- **Describe what you want**, e.g. `mimi (typh) holding a cup`. PUPPYTRINITY turns that into real board tags (`mimi_(typh)`, `holding_cup`), shown as chips with post counts. Remove chips, add tags, or pick a suggestion for words it couldn't match. Typing tags directly works too. It understands:
  - **Names, any word order:**
    - "miku" → hatsune_miku
    - "makima" → makima_(chainsaw_man)
    - "marin kitagawa" → kitagawa_marin
    - "kafka honkai star rail" → kafka_(honkai:_star_rail)
  - **Names in context:**
    - "frieren and fern" means Fern the character, not the plant.
    - "asuka and rei" picks both from Evangelion.
    - When a word could mean something else, its chip has a ▾ to switch.
  - **Series:** a series implied by a character is dropped, because searching both would only narrow the results. "rem from re zero" → rem_(re:zero), with the chip noting "series: … (implied)".
  - **Descriptions:**
    - "girl with long silver hair and red eyes" → 1girl, long_hair, grey_hair, red_eyes
    - "rainy city" → rain, city
  - **Leaving things out:**
    - "without hat", "no twintails" and "-hat" are left out of the results, shown as red chips.
    - A chip's "−" turns it into an exclusion, and "+" turns it back.
    - Real tags like "no humans" stay tags.
  - **Typos:** "hatsume miku" → hatsune_miku, with "showing … for …" so you know.
  - **Accuracy:** on 55 realistic test descriptions it gets every tag right, against 55% for the previous version. On 30 more it was never tuned on, it got 87% right on the first run and 93% after two general fixes. The misses are judgment calls, like "bocchi" giving the series rather than the character.
- **Sources:** 18 sites searched at once, grouped in Settings. Duplicates are merged and shown as "also on", including Pixiv posts that were reposted to boards. Results load as you scroll.
  - **Anime boards:** Danbooru, Safebooru, Gelbooru*, e621/e926, Yande.re, Konachan, Zerochan, Sankaku, TBIB.
  - **Artists & communities:** Pixiv*, DeviantArt*, Tumblr*, Reddit* (curated SFW anime-art communities only) and Bluesky*.
  - **Wallpapers & animation:** Wallhaven (anime wallpapers) and Sakugabooru (anime animation clips).
  - **NSFW boards:** Rule34* and Xbooru.
  - \* needs a free key or login (Settings). Sites that still need one show a 🔑, and the status line offers "+N more sites with a free key".
  - Wallhaven, DeviantArt, Tumblr, Reddit and Bluesky have no per-image tags. They're searched by the character (or series/artist) name, used in **SFW mode only**, and ranked lower when your search has extra descriptive tags they can't check.
- **Each site gets your tags in its own naming:** Zerochan uses "Hatsune Miku", Pixiv uses Japanese names (初音ミク), and e621 has its own conventions. If a site lacks one of your descriptive tags but has the character/series/artist, it's still searched and its results are ranked lower as partial matches; if it lacks the character itself, it's skipped and the "sites skipped" note says why.
- **More specific tags count:** searching `cup` also accepts posts tagged `mug`, `teacup` and so on, which helps on sites that don't add the general tag themselves.
- **Close matches continue the feed:** when the exact matches run out (or there are few), a divider appears and close matches follow. These are pictures with the character/series/artist, ranked by how many of your other tags they have, plus results from sites that lack one of your tags. Each shows what it's missing.
- **Refine row (Pinterest-style):** under your chips, PUPPYTRINITY suggests what's in a good share of the results, mostly scenes, activities, objects and outfits rather than what a character always looks like (e.g. for Frieren: dress, smile, outdoors, holding staff). Click one to add it. A series search also shows its main characters.
- **Recent searches:** click the empty search box to see your last 15 searches. You can clear them.
- **Fast first results:** each batch waits about 3 seconds at most. Slower sites keep loading and join as you scroll; the status line shows "N of M sites so far". The next batch is fetched while you look at the current one. Tag knowledge is saved in `PUPPYTRINITY\_cache` so searches stay fast after a restart.
- **No AI** hides anything tagged as AI-generated (`ai-generated`, `novelai`, `stable_diffusion`...) or posted from AI sites. Wallhaven, DeviantArt, Tumblr, Reddit and Bluesky don't label AI images reliably, so with No AI on, only their posts from before August 2022 (before AI image generators took off) are shown.
- **NSFW** needs an 18+ confirmation. Content tagged as involving minors, and photos/real people, is always excluded, and searches for it are refused. SFW mode shows general-rated images only. The sexualised-minors categories themselves (loli, shota and their variants) are refused as searches and never shown, **in SFW mode too**. Ordinary words like "child" are fine in SFW, and "lolita fashion" (a clothing style) still works.
- **Click an image** for the big view: open the post, open the original (Pixiv/X/...), save the full file (to `PUPPYTRINITY\saved`), find its source, or click any tag to add it to your search.
- **Autocomplete:** suggestions with post counts appear as you type, in the search box and the "+ add tag" box. Use the arrow keys and Enter/Tab, or click.
- **Ranking: one feed, best to worst across all sites.**
  - **Best (all time):** each site is asked for its top images for your search. Every image gets one quality score from (mostly) its position in that site's own best-first list plus its popularity measured against that site's typical scores, adjusted by how well-curated the site is. Then all sites are merged in that order, so scrolling really goes from best to worst. Memes, text-heavy images, comic pages, sketches, low resolution, watermarks and JPEG artifacts rank lower.
  - **Trending:** what's getting votes quickly right now (votes relative to age).
  - **Newest:** newest first.
  - Pixiv popularity sorting needs Pixiv Premium; without it Pixiv results are ranked by bookmarks.
- **Smarter order:**
  - **Focus:** when you search for a character, pictures about *them* (solo or with the other characters you named) rank above crowded group shots.
  - **Variety:** at most 2 pictures by the same artist in any 20, so one prolific artist can't fill the top. The rest follow a little later. Variants of one picture (parent/child posts) show once, with the others listed under it.
  - **Favourites count:** where sites report how many people saved a picture (Danbooru, e621, Sankaku), that counts alongside its score.
  - **Calibration:** each site's typical scores are measured from random posts in the background, once a month, so scores from different sites compare fairly.
- **For you** (Settings, on by default, all local):
  - **What it learns from:** the artists and characters in your favourites, saved images, pictures you look at for more than 3 seconds, and 👎 "show fewer like this" (hover any picture).
  - **Limits:** it moves a picture by at most 20%, so quality still decides the order.
  - **Explained:** cards it lifted show "✦ for you" (hover: "You saved 12 by …").
  - **Reset:** "Forget what it learned" in Settings.
- **Hide low quality** (on by default): skips low-resolution images, rough sketches, comic/4koma pages, screencaps and text-focus images. The status line says how many were skipped.
- **Pinterest-style grid:** results fill the columns left to right in rank order, and loading more never moves what's already on screen. Images are sharp mid-size versions (about 480–650 px wide) instead of the sites' tiny previews.
- **Hover actions:**
  - ♥ save.
  - ⧉ **More like this:** searches the same character plus the picture's two most distinctive tags.
  - ◐ **Similar look:** optional, see below.
  - ↗ open the post.
  - 👎 show fewer like this.
- **Media:** Images + GIFs/videos, Images only, or GIFs & videos only. Video mode asks the boards that have animations (Danbooru, Gelbooru, Sankaku, TBIB, e621, Rule34, Xbooru, Sakugabooru) for animated posts only.
- **Sort and filter** the loaded results: newest or largest; by minimum size (HD/2K/4K); by shape (portrait, phone wallpaper, landscape, square); by site. Your choices are remembered.
- **Merge near-duplicates** (on by default): the same picture re-uploaded at another size or slightly edited is shown once, with the other copies listed as "Similar copy on …".

## Mimi (Typh) and character presets
Under the search box, **Start with: Mimi (Typh)** searches the canonical Danbooru tag `mimi_(typh)` without typing it. Typing "mimi", "mimi typh" or "typh mimi" resolves to the same tag; a bare "mimi" is her unless you add a series ("mimi from …"), and other characters called Mimi stay one click away in the chip's suggestion list. Exact-character matches outrank popular unrelated pictures, and solo/relevant pictures are preferred. The preset knows only the tag: it invents no appearance, age or lore, and never narrows searches that don't name her. Settings can turn the bare-name shortcut off.

## Ranking
The toolbar has five modes: **Best match** (what you described first, then quality and popularity), **Best quality**, **Trending**, **Newest** and **For you** (your favourites and 👍/👎 weigh much more). Each picture's score is built from separate signals (how well it matches the words and the character, image quality, popularity measured per site and trusted according to how much data there is, recency, your taste, site reliability) behind a relevance gate, so an unrelated popular picture can't beat an exact match. Open a picture and expand **Why is this ranked here?** to see the reasons; 👍/👎 teach only this PC (with decay, per-character, resettable in Settings). An optional model can also check how well each picture *looks like* your words. Benchmark of old vs new ranking (synthetic data, stated assumptions): [docs/ranking-benchmark.txt](docs/ranking-benchmark.txt).

## Generate (optional)
The **Generate** tab makes pictures on your PC (Animagine XL 4.0, an 8 GB NVIDIA card is enough) or through Alibaba Model Studio: text-to-image, from a picture, edit, reference pictures, seeds, a library of what you made. Nothing is downloaded until you confirm the size. Details, exact model files and licences, hardware table, safety rules and what is and isn't verified: [docs/GENERATION.md](docs/GENERATION.md). An **optional** third provider runs Qwen-Image 2.1 with the Omni LoRA through a ComfyUI you install yourself; it needs far more memory than an 8 GB card is known to handle and has not been run on real weights: [docs/COMFYUI-QWEN.md](docs/COMFYUI-QWEN.md).

## Keys vault and profile folder
Settings → **Keys vault** encrypts every API key and password (AES-256-GCM, Argon2id) with a passphrase only you know, keeps an automatic encrypted backup, and lets you keep the whole profile on another drive (`D:\TrinityProfile`, or start `PUPPYTRINITY.exe -profile D:\TrinityProfile`). If that drive is missing Trinity warns you instead of creating an empty profile. To restore after reinstalling Windows: Settings → Restore from a backup. **If every copy of the backup is lost, or you forget the passphrase, nothing can recover your keys.** Full guide: [docs/VAULT.md](docs/VAULT.md).

## More sources
Derpibooru, Furbooru, AIBooru, Openverse, Brave Image Search, Flickr, Mastodon, Lemmy and your own Danbooru/Moebooru/Gelbooru/Philomena boards (Settings). All off by default and marked beta: they were built from each service's documentation and need **Test sites** on your network to confirm. General web sources stay out of character searches unless you pick them. See [docs/SOURCES.md](docs/SOURCES.md).

## Favourites, following and downloads
- **Favourites:** hover over an image and click ♥ (or use the button in the big view). The Favourites tab keeps them, with a local thumbnail, on your PC.
- **Boards:** sort favourites into named boards (Wallpapers, Refs, a character...). "+ Board" makes one, and new ♥ go to the last board you used; "Board…" in the save message or the big view moves an image. Download saves just the board you're looking at.
- **Follow a search:** click "☆ Follow this search" (anything you left out, like "−hat", stays left out). Each time PUPPYTRINITY starts it checks your followed searches, and the Following tab shows how many images are new. Opening a follow marks new images with a NEW badge.
- **Download all:** saves every result currently shown (after filters), or all favourites, into `PUPPYTRINITY\saved\<search>` at full size. Files are named `artist - character - site_id`, and an `_index.csv` lists each file's post, original source and tags.

## Agent
Tell it what you want in your own words and it does the searching. For example: "find me a rem and ram wallpaper for my 1440p monitor, no swimsuits", then "darker", "phone version", "more" or "more like #2".
- **What it does:**
  1. Works out *what* to find, *what* to leave out and the format (desktop or phone wallpaper, profile picture, banner, minimum resolution, newest or trending, how many).
  2. Runs the app's normal search across your sites.
  3. Checks every result against what you asked for, including the size, the shape and that only the characters you named are in it. On sites without a character list it reads the tags and counts.
  4. If too few fit, it loosens one rule at a time and tells you what it loosened.
  5. It remembers the conversation, so follow-ups work. "Open this search in the feed" continues in the Search tab.
- **Basic mode** works straight away: plain-word rules for all of the above.
- **Smart mode** adds a local language model for free-form wording:
  - **The model:** Qwen3-4B-Instruct (Apache-2.0), run by Mozilla's llamafile.
  - **Install:** one click in the Agent tab. It's a one-time 2.6 GB download, resumable and checked against fixed checksums.
  - **Private:** it runs only on your PC. No account, no API key, and nothing is sent anywhere except the searches themselves.
  - **Speed:** it uses your graphics card through Vulkan (NVIDIA, AMD or Intel) and falls back to the CPU on its own. Typical answers take 1–2 s on a graphics card and a few seconds on a CPU.
  - **Memory:** it's unloaded after 15 idle minutes.
  - **Settings → Agent** turns the model or the graphics card off.
  - **Who decides what:** the model only reads *what* you want. The format, follow-ups and exclusions come from your plain words, so it can't invent things or drop what you said.
- **Same rules as search:** the same safety rules and site settings apply.
- **Antivirus:** if your antivirus blocks `llamafile.exe`, allow it (`PUPPYTRINITY\models\agent`) and click Install again.

## GIF maker
Bring a picture to life the way a 2D animator would. **Nothing is redrawn by AI:** the original pixels are moved, so the artist's exact look stays.
- **Open a picture:** ✦ Animate this on any result, or drop a file, paste one, or give a link.
- **Describe it,** e.g. "snow falling at night, her hair blowing in the wind", then give feedback: "hair moves more", "slower", "no zoom", "less obvious", "petals bigger".
- **Adjust by hand:** every effect has sliders, every change is a version, and Undo goes back.
- **Effects:**
  - **Motion:** depth (parallax), breathing, hair and cloth sway, water ripple. For sway and ripple you paint the area with the brush. The character is found automatically by a small outline model (isnet-anime, Apache-2.0).
  - **Camera:** slow zoom, drift.
  - **Particles,** drawn as simple hand-made shapes: snow, rain, cherry petals, autumn leaves, sparkles, fireflies, floating light dust.
  - **Light:** glow pulse, candle flicker, colour moods (night, sunset, warm, cool, dream).
- **Smooth and seamless:** every motion repeats a whole number of times per loop, so the last frame flows into the first with no jump.
  - **GIF** plays at a true 50 fps. GIF frame times are whole hundredths of a second, so 50 is the smoothest a GIF can be; 60 isn't possible.
  - **MP4** is 60 fps.
  - GIFs use one palette for the whole loop and a fixed dither pattern, so colours don't flicker or crawl between frames.
- **Files** are saved in `PUPPYTRINITY\saved\gifs`.
  - A 720 px, 4 s GIF is usually 3–15 MB.
  - MP4 looks better and is about 5× smaller.
- **Setup:** one click, about 290 MB (libraries plus the outline model).
- **Uploads:** pictures you upload or link (not from a search) are first checked by a small tagging model (WD tagger, 380 MB, one time). The same rules apply as in search:
  - In SFW mode, only pictures rated safe.
  - Never anything involving minors.
  - In NSFW mode, no real people or photos.

## Similar look (optional)
◐ finds pictures that *look* like one you pick: style, colours, composition, not just the same tags. It collects about 160 pictures of the same character or series and ranks them with a small image model.
- **Install:** Settings → Similar look → Install. That's a one-time download of about 90 MB (CLIP image model, MIT licence), checked against a fixed checksum. It runs on your CPU at about 0.04 s per picture.
- **Speed:** the first time for a picture takes 10–15 s; repeats are about 1 s.
- **Measured:** with 36 pictures by 12 artists, it put the same artist's other pictures in its top 7 about twice as often as matching tags did (23% vs 12%; normal order: 3%).

## Strict No-AI (optional)
"No AI" only catches images that are *tagged* as AI, and tagging is inconsistent on Pixiv, Zerochan and Sankaku. Strict mode adds a detector model that checks every result. Turn it on in **Settings → Strict No-AI → Install detector** (a one-time download of about 1 GB; it runs on your CPU).

Measured on 60 labelled anime images: it caught **15 of 20** AI images, but also wrongly flagged **6 of 40** human drawings. On a real search it marked about 1 in 8 results, mostly older human art. So it **marks** suspected images with an "AI? 87%" badge by default. Choose "Hide" only if you accept losing some human art.

## Phone access (optional)
Use PUPPYTRINITY from your phone or tablet while both devices are on the **same trusted home Wi-Fi**:
1. Open **Settings → Phone access**, enable Wi-Fi access and set a password of at least **10 characters**. Save and restart PUPPYTRINITY.
2. On Windows, approve the firewall prompt if it appears. Trinity creates a rule for its TCP port limited to the **Private** network profile and your local subnet. If you decline the prompt, open Settings → Phone access on the PC, copy the firewall command, and run it in an Administrator terminal. Make sure Windows identifies your home Wi-Fi as a **Private** network.
3. On the PC, reopen **Settings → Phone access**. The app displays every detected private network address; copy one and open it on your phone, e.g. `http://192.168.1.20:7870`.
4. Log in using the password you set. Your searches and downloads run on the PC.

The login is rate-limited (five failed attempts per 10 minutes) and sessions expire after 30 days; you can log out from Settings on the phone. Phone access is plain HTTP intended only for a trusted private LAN: **never use public Wi-Fi and never forward the port from your router to the internet**. GPU generation, the encrypted keys vault and profile-folder management remain available only on the PC. Search, Agent, Find source, GIF maker, favourites and follows work from the phone.

\* Gelbooru and Rule34 need a free API key now (Settings). Pixiv needs a one-time login (Settings).

## Find source
Pasted links must be public web addresses. Addresses on your PC or home network (localhost, 192.168.x.x, router.lan…) are refused, even when a site redirects to them.

Drop an image, paste one (Ctrl+V), or give a URL. PUPPYTRINITY checks:
- **IQDB:** free; covers Danbooru, Gelbooru, Yande.re, Konachan, anime-pictures...
- **SauceNAO:** Pixiv, X, DeviantArt, manga and more. Needs a free API key (Settings).
- **trace.moe:** anime screenshots, giving the episode and timestamp.

It then follows the best match to the artist's **original post**, artist name and characters. Buttons open the same image in Google Lens, Yandex, Bing, TinEye and ascii2d. Your image is uploaded to those services to search.

## Settings (all optional, stored only on your PC)
**Test sites** (top of Settings) checks every site with a tiny search and shows which work, which need a key (with a "set up" link) and which are blocked from your network.

| Key | What it adds |
|---|---|
| Pixiv (Connect) | Pixiv search: where most artists post first. Settings walks you through it: open the login, press F12 → Console, log in, then paste the `pixiv://…code=…` line within a minute |
| SauceNAO API key | Pixiv/X/DeviantArt sources in Find source |
| Gelbooru user ID + API key | Gelbooru results (paste the whole `&api_key=…&user_id=…` line into either field) |
| Rule34 user ID + API key | Rule34 results (NSFW mode) |
| DeviantArt client ID + secret | DeviantArt results ([register an app](https://www.deviantart.com/developers/apps), grant type "Client Credentials") |
| Tumblr API key | Tumblr results ([register an app](https://www.tumblr.com/oauth/apps), copy the OAuth consumer key) |
| Reddit client ID | Reddit results from curated SFW anime-art subreddits ([create an app](https://www.reddit.com/prefs/apps), type "installed app") |
| Bluesky handle + app password | Bluesky results (use an app password, never your real password) |
| Danbooru / e621 username + key | Higher rate limits |
| Anthropic API key | Smarter description → tags (suggestions are still checked against the real tag list) |
| Flickr / Brave API key, Openverse client id+secret, Derpibooru key, Mastodon server+token, Lemmy server | The matching [new sources](docs/SOURCES.md) |
| Alibaba Model Studio API key, region, model ids | Hosted image generation ([docs/GENERATION.md](docs/GENERATION.md)) |
| Keys vault | Encrypts all of the above; backup and restore; profile folder ([docs/VAULT.md](docs/VAULT.md)) |
| Blacklist | Tags you never want to see |

## Limits
- Danbooru allows only 2 tags per search without a paid account (in Best mode the sort uses one of them). For multi-tag searches PUPPYTRINITY asks Danbooru two ways at once: your rarest tag best-first, with the rest checked here, plus your two rarest tags newest-first. A combination that isn't among the top ~600 posts of the rarest tag is left to the second way and the close matches.
- Leaving tags out works fully on the boards that use Danbooru-style names. Zerochan and Pixiv are checked by the tag names they share. Sites without per-picture tags (Wallhaven, DeviantArt, Tumblr, Reddit, Bluesky) are skipped while you leave something out, because they can't check it.
- Descriptions are matched to Danbooru's tag names. e621 and Yande.re name some things differently, so they may return less for the same description.
- Pixiv search tries exact Pixiv tags first, then looser partial matching if that finds nothing. Character and series searches work best there. Descriptive tags without a Japanese name are searched in English.
- The extra sort/filter menus apply to the results loaded so far (the ranking mode and "Hide low quality" re-run the search). Scroll further to load more.
- Thumbnails are cached in `PUPPYTRINITY\_cache\thumbs` (up to 500 MB, oldest removed first) so nothing is downloaded or resized twice.
- Sankaku limits anonymous searches to 4 tags and rate-limits heavy use, so it may pause for a minute after many searches.
- X/Twitter can't be searched (no public API). X posts are found through Find source and the boards' "original post" links.
- anime-pictures.net isn't included: its API blocks automated apps with a Cloudflare check.
- Not included on purpose: Rule34.paheal and rule34video (they mix in real people, and their content can't be checked tag by tag), realbooru/3dbooru (real people), lolibooru, CubFur and other cub-themed boards. AIBooru is available as an opt-in beta source.
- TBIB, Xbooru, Wallhaven, Sakugabooru, DeviantArt, Tumblr, Reddit and Bluesky are new. The ones marked "beta" in Settings were built from each site's documentation; **Test sites** shows whether they work from your network.
- Sites that keep failing are paused automatically (3 minutes after rate-limiting, 10 minutes after other errors), so one broken site doesn't slow every search. **Test sites** lifts the pause for any site that works again.
- A description is limited to about 30 words and a search to 12 tags (and 12 left out), so a pasted paragraph or random words can't trigger hundreds of lookups.
- e621/e926 sometimes shows a Cloudflare check to some networks. If so, the app says so for that source.

## For developers
`python -m puppytrinity.app` (or `--browser`) runs it from source after `pip install -r requirements.txt`. `launcher/build.sh` builds the exe (needs Go) into `dist/`; the zip in `download/` is that build. `pip install pytest && python -m pytest tests` runs the offline tests: the description→tags resolver against a fake Danbooru, source parsers against fixtures, ranking, query planning, close matches, variety, taste, safety, the HTTP layer, the agent's planning and result checks, and the GIF engine (seamless loops, 50 fps output, words → effects, input safety; needs `numpy opencv-python-headless imageio-ffmpeg`). `python tests/eval_interpret.py` (and `--holdout`) is the live description→tags benchmark; `python tests/bench_ranking.py` re-runs the ranking benchmark (`--ablate` for the ablations). Generation tests that run a real (tiny) diffusers pipeline need `torch diffusers transformers accelerate` and skip themselves otherwise; the CLIP tests need `TRINITY_CLIP_DIR` (see `tests/test_semantic.py`).
