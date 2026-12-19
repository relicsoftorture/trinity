"""Search across all enabled sources at once: merge duplicates, filter, rank, paginate.

Each site's results go into its own buffer (already filtered, de-duplicated and
sorted by the chosen ranking). Every "load more" takes the next ~60 posts across
all buffers in true global order (best / trending / newest, see ranking.py), and
refills a buffer from its site only when it runs low. So the feed really goes best
to worst across sites, and the page never receives hundreds of cards at once.

Sites only accept a few tags per query (Danbooru: 2), so we send the rarest tags
and check the rest locally. A site that lacks a general tag still contributes posts
matching your character/series/artist, ranked lower and marked "missing: ...".
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from dataclasses import dataclass, field

import httpx

from . import characters, images, net, prefs, ranking, relevance, safety, semantic, sources, translate

TRANSLATED = {"yandere", "konachan", "e621", "zerochan", "pixiv", "sakugabooru"}
NEEDS_KEY = {"gelbooru": ("gelbooru_user_id", "gelbooru_api_key"),
             "rule34": ("rule34_user_id", "rule34_api_key"),
             "pixiv": ("pixiv_refresh_token",),
             "deviantart": ("deviantart_client_id", "deviantart_client_secret"),
             "tumblr": ("tumblr_api_key",),
             "reddit": ("reddit_client_id",),
             "bluesky": ("bluesky_handle", "bluesky_app_password"),
             "brave": ("brave_api_key",), "flickr": ("flickr_api_key",)}
MEDIA = ("all", "images", "video")
BATCH = 60            # cards per "load more"
REFILL_BELOW = 15     # refill a site's buffer when it holds fewer than this
MAX_ROUNDS = 4        # page fetches per site per batch, at most
FIRST_BUDGET = 3.0    # seconds the first batch may take (slow sites join the next batch)
MORE_BUDGET = 3.5     # seconds a "load more" batch may take
CLOSE_MIN = 40        # fewer exact results than this: continue with close matches
ARTIST_WINDOW, ARTIST_MAX = 20, 2   # variety: at most 2 cards by one artist in any 20
ARTIST_MAX_CHARACTER = 4            # ...but when you search a specific character, her best artists may repeat more
BEST_FIRST = ("match", "quality", "foryou")   # modes where sites are asked for their best posts first
DRY_PAGES = 3         # a site checking tags locally that found no full match in 3 pages stops
UNTRANSLATED = {"danbooru", "gelbooru", "safebooru", "rule34", "sankaku", "tbib", "xbooru"}


@dataclass
class SourceState:
    src: sources.Source
    server_tags: list[str]
    local_tags: set[str]
    page: int = 1
    done: bool = False
    error: str = ""
    note: str = ""                                   # informational: skipped / partial / fallback
    missing: list[str] = field(default_factory=list)  # searched tags this site doesn't have
    needs_key: bool = False                           # skipped: no key/login set up yet
    buffer: list = field(default_factory=list)
    fetched: int = 0                                  # posts seen from this site, in its order
    taken: int = 0                                    # posts already shown from this site
    kept: int = 0                                     # posts that passed the filters, in site order
    pending: object = None                            # running fetch (asyncio.Task) or None
    lane: str = ""                                    # second query lane for the same site


@dataclass
class Session:
    id: str
    query: list[str]                 # all requested tags
    nsfw: bool
    no_ai: bool
    blacklist: set[str]
    states: list[SourceState]
    mode: str = "match"              # match / quality / trending / newest / foryou (ranking.MODES)
    ctx: object = None               # ranking.Context: what the search is about
    hide_low: bool = True            # drop low-quality posts (lowres, sketches, comics...)
    seen: dict = field(default_factory=dict)    # identity key -> Post
    relaxed: bool = False
    missing_ok: list[str] = field(default_factory=list)   # tags not required (relaxed mode)
    expand: dict = field(default_factory=dict)             # tag -> more specific tags that satisfy it
    created: float = field(default_factory=time.time)
    total: int = 0
    dedupe: bool = True                                     # merge near-identical pictures
    hashes: list = field(default_factory=list)              # [(dhash, Post)]
    hidden_low: int = 0
    media: str = "all"                                      # all / images / video
    exclude: set = field(default_factory=set)               # tags the person doesn't want
    expand_ex: dict = field(default_factory=dict)           # excluded tag -> more specific tags
    core: list = field(default_factory=list)                # relaxed: the tags kept as required
    fallback: "Session | None" = None                       # close-match session after exact runs out
    fallback_factory: object = None                         # async () -> Session
    fallback_task: object = None                            # close-match session being prepared
    close_started: bool = False
    char_query: list = field(default_factory=list)          # searched characters (for focus)
    taste: dict | None = None                               # prefs.snapshot() when "For you" is on
    semantic_vec: object = None                             # semantic.text_vec(...) when image-text matching is on
    recent: deque = field(default_factory=lambda: deque(maxlen=ARTIST_WINDOW))   # artists just shown
    families: dict = field(default_factory=dict)            # family key -> first post shown
    carry: list = field(default_factory=list)               # held back for variety, shown next
    partial: list = field(default_factory=list)             # from sites lacking a tag: close matches

    @property
    def done(self) -> bool:
        return all(s.done and not s.buffer and s.pending is None for s in self.states)


_sessions: dict[str, Session] = {}


def _plan(src: sources.Source, ordered: list[str], nsfw: bool, no_ai: bool,
          exclude: list[str] = ()) -> tuple[list[str], set[str]]:
    """Which tags go to the site, which are checked locally."""
    order = src.order_tag()                    # e.g. order:score (counts as a tag on most sites)
    rating = src.rating_tag(nsfw)
    free = rating if rating and src.free_rating else None    # sent, but uses no tag slot
    if free:
        rating = None
    if order and rating and src.tag_limit <= 2:
        # tag + rating + order won't fit in 2 tags; the SFW rating matters more
        order = None
        src.popular = False                    # results come newest-first: position isn't quality
        src.note = (f"{src.name}: 'best' + SFW doesn't fit its 2-tag limit, "
                    "so its newest SFW posts are ranked here")
    slots = src.tag_limit - (1 if order else 0)
    if rating and slots <= 2 and len(ordered) >= 2 or rating and slots <= 1:
        # Few slots: content tags narrow far more than a rating filter does.
        # The rating is still enforced locally for every post (safety.allowed).
        rating = None
    room = slots - (1 if rating else 0)
    server = ordered[:max(1, room)]
    extra = []
    left = slots - len(server) - (1 if rating else 0)
    if src.key in ("zerochan", "pixiv"):
        wanted = []   # no "-tag" syntax there; filtering happens locally (safety.allowed, is_ai)
    else:
        wanted = safety.server_excludes(nsfw) + (["-ai-generated" if src.key != "e621" else "-ai_generated"]
                                                if no_ai else [])
        if src.key in UNTRANSLATED:          # same tag names as the search: exclude server-side
            wanted += ["-" + t for t in exclude]
    for t in wanted:
        if left > 0:
            extra.append(t)
            left -= 1
    local = set(ordered) - set(server)
    return server + ([rating] if rating else []) + ([free] if free else []) + extra + ([order] if order else []), local


async def new_session(client: httpx.AsyncClient, query: list[str], info: dict, nsfw: bool, no_ai: bool,
                      settings: dict, enabled: list[str], relaxed_core: list[str] | None = None,
                      explicit_sources: bool = False,
                      dedupe: bool = True, mode: str = "best", hide_low: bool = True,
                      media: str = "all", exclude: list[str] | None = None) -> Session:
    media = media if media in MEDIA else "all"
    mode = ranking.normalize_mode(mode)
    exclude = [t for t in dict.fromkeys(exclude or []) if t not in query]
    counts = {t: (info.get(t) or {}).get("count", 0) for t in query}
    # rarest first: the most selective tags are the ones worth sending to the site
    base = relaxed_core if relaxed_core else query
    ordered = sorted(dict.fromkeys(base), key=lambda t: counts.get(t, 0))
    core_cats = ("character", "copyright", "artist")

    async def prepare(key):
        cls = sources.ALL.get(key)
        # untagged (keyword) sites can't be safety-checked per post: SFW mode only
        if not cls or (cls.nsfw_only and not nsfw) or ((cls.sfw_only or cls.keyword) and nsfw):
            return None
        if media == "video" and not cls.has_video:
            return None                         # this site has no animations to offer
        src = cls(settings)
        if cls.general and not explicit_sources and any(
                (info.get(t) or {}).get("category") in ("character", "copyright") for t in query):
            return SourceState(src, [], set(), done=True,
                               note=f"{src.name}: not used for character/series searches (general web images); "
                                    "choose it in the site list to search it anyway")
        src.popular = mode in BEST_FIRST        # trending/newest: newest pages, ranked here
        need = NEEDS_KEY.get(key)
        if need and not all(settings.get(k) for k in need):
            what = "connect your account" if key == "pixiv" else "add a free API key"
            return SourceState(src, [], set(), done=True, needs_key=True,
                               note=f"{src.name}: {what} in Settings to include it")
        why = net.paused(key)
        if why:
            return SourceState(src, [], set(), done=True, note=f"{src.name}: {why}")
        ai_note = (f"{src.name} doesn't label AI images, so No AI shows only its posts from before 2022-08"
                   if no_ai and not cls.labels_ai else "")
        if cls.keyword:
            if exclude:      # no per-post tags there: can't keep the excluded things out
                return SourceState(src, [], set(), done=True,
                                   note=f"{src.name}: skipped, it can't leave out {', '.join(exclude)}")
            # searched by name: the character (or series/artist); other tags can't be checked
            core = next((t for t in ordered if (info.get(t) or {}).get("category") == "character"), None) \
                or next((t for t in ordered if (info.get(t) or {}).get("category") in core_cats), None) \
                or ordered[0]
            rest = [t for t in ordered if t != core]
            return SourceState(src, [sources.keyword(core)], set(), missing=rest, note=src.note or ai_note)
        base_tags = ordered + (["animated"] if media == "video" and not cls.all_video else [])
        tags, missing = base_tags, []
        if key in TRANSLATED or cls.translate_kind:
            tags, missing = await translate.for_source(client, key, base_tags, info, src.headers())
            if missing:
                kept_core = [t for t in base_tags if t not in missing
                             and (info.get(t) or {}).get("category") in core_cats]
                if not kept_core:
                    return SourceState(src, [], set(), done=True,
                                       note=f"{src.name}: no tag for {', '.join(missing)} there")
                # partial: search what it has (incl. the character/series), rank these lower
        server, local = _plan(src, tags, nsfw, no_ai, exclude)
        note = src.note or ai_note or (f"{src.name}: has no tag for {', '.join(missing)}; its results are "
                                       "partial matches, ranked lower" if missing else "")
        main = SourceState(src, server, {t.lower().replace(" ", "_") for t in local}, note=note, missing=missing)
        if key == "danbooru" and mode in BEST_FIRST and len(tags) >= 2 and not relaxed_core:
            # Danbooru's 2-tag limit: lane A = rarest tag + best-first (rest checked here);
            # lane B = both rarest tags, newest-first, ranked here. Same posts merge.
            src2 = cls(settings)
            src2.popular = False
            server2, local2 = _plan(src2, tags, nsfw, no_ai, exclude)
            lane_b = SourceState(src2, server2, {t.lower().replace(" ", "_") for t in local2}, lane="all matches")
            return [main, lane_b]
        return main

    async def safe_prepare(key):
        try:
            return await prepare(key)
        except Exception as e:  # noqa: BLE001 - one site's setup problem mustn't sink the search
            from . import config
            config.log_exception(f"preparing {key}")
            cls = sources.ALL.get(key)
            if not cls:
                return None
            return SourceState(cls(settings), [], set(), done=True,
                               error=f"{cls.name}: couldn't prepare the search ({type(e).__name__})")

    exp_task = asyncio.ensure_future(translate.expansions(client, list(query) + exclude))
    prepared = await asyncio.gather(*[safe_prepare(k) for k in enabled])
    states = []
    for st in prepared:
        if isinstance(st, list):
            states += st
        elif st:
            states.append(st)
    bl = set((settings.get("blacklist") or "").lower().split())
    expand = await exp_task
    s = Session(uuid.uuid4().hex[:12], list(query), nsfw, no_ai, bl, states, mode=mode, hide_low=hide_low,
                media=media, exclude=set(exclude),
                char_query=[t for t in query if (info.get(t) or {}).get("category") == "character"],
                taste=prefs.snapshot() if str(settings.get("personalize", "1")) == "1" else None,
                expand_ex={t: expand.get(t, set()) for t in exclude},
                relaxed=bool(relaxed_core), core=list(relaxed_core or []),
                missing_ok=[t for t in query if relaxed_core and t not in relaxed_core],
                expand={t: expand.get(t, set()) for t in query}, dedupe=dedupe)
    if semantic.enabled(settings):
        try:
            s.semantic_vec = await asyncio.to_thread(semantic.text_vec, semantic.caption(
                [t for t in query if (info.get(t) or {}).get("category") != "artist"]))
        except Exception:  # noqa: BLE001 - optional signal: never break a search over it
            s.semantic_vec = None
    s.ctx = ranking.Context(
        query=list(query), cats={t: (info.get(t) or {}).get("category", "general") for t in query},
        char_query=list(s.char_query), expand=s.expand, mode=mode,
        preset=characters.for_query(query))
    _sessions[s.id] = s
    for old in [k for k, v in _sessions.items() if time.time() - v.created > 3600]:
        _sessions.pop(old, None)
    return s


def get(session_id: str) -> Session | None:
    return _sessions.get(session_id)


def _has(tags: set[str], t: str, expand: dict) -> bool:
    """Post has tag t, or a more specific tag that implies it (cup <- mug, teacup)."""
    return relevance.has(tags, t, expand)


def _match_info(post: sources.Post, wanted: list[str], expand: dict) -> tuple[float, list[str]]:
    """Relaxed mode: how well a post matches the tags that weren't required."""
    score, missing = 0.0, []
    for t in wanted:
        if _has(post.tags, t, expand):
            score += 1
        else:
            words = set(t.replace("(", "").replace(")", "").split("_"))
            if any(w in post.tags for w in words if len(w) > 2):
                score += 0.5          # e.g. wanted holding_cup, post has cup
            else:
                missing.append(t)
    return score, missing


async def _refill(client: httpx.AsyncClient, s: Session, st: SourceState) -> None:
    """Fetch the site's next page into its buffer (filtered, de-duplicated, ranked)."""
    try:
        posts = await st.src.fetch(client, st.server_tags, st.page, s.nsfw)
    except sources.SourceError as e:
        st.error, st.done = str(e), True
        if "API key" not in str(e):          # a missing key isn't the site failing
            net.failed(st.src.key, str(e).split(": ", 1)[-1])
        return
    except Exception as e:  # noqa: BLE001 - a broken site must not break the whole search
        from . import config
        config.log_exception(f"fetching from {st.src.name}")
        detail = config.scrub(str(e))[:90]
        st.error, st.done = f"{st.src.name}: {type(e).__name__}{': ' + detail if detail else ''} (details in errors.log)", True
        net.failed(st.src.key, type(e).__name__)
        return
    net.ok(st.src.key)
    st.page += 1
    if st.src.note:
        st.note = st.src.note
    if not posts:
        st.done = True
        return
    ranked = st.src.ranked()
    arrived = []
    for p in posts:
        st.fetched += 1
        if not all(_has(p.tags, t, s.expand) for t in st.local_tags):
            continue
        if s.exclude and any(_has(p.tags, t, s.expand_ex) for t in s.exclude):
            continue
        if not safety.allowed(p.tags, p.rating, s.nsfw, s.blacklist):
            continue
        if s.no_ai and p.is_ai:
            continue
        if s.no_ai and not st.src.labels_ai and not (0 < p.created_ts < sources.AI_ERA):
            continue                       # site doesn't label AI: only pre-AI-era posts
        if s.media == "video" and not p.is_video:
            continue
        if s.media == "images" and p.is_video:
            continue
        if s.hide_low and s.mode != "newest" and ranking.is_low_quality(p):
            s.hidden_low += 1
            continue
        ids = p.keys or [f"{p.source}:{p.id}"]      # sites without file hashes: by post id
        first = next((s.seen[k] for k in ids if k in s.seen), None)
        if first:   # same artwork on another site (same file, or same Pixiv post)
            if p.source != first.source and all(a["source"] != p.source for a in first.also_on):
                first.also_on.append({"source": p.source, "post_url": p.post_url})
            continue
        for k in ids:
            s.seen[k] = p
        p.missing_tags = list(st.missing)
        p.focus = ranking.focus(p, s.char_query)
        if s.taste:
            p.pref, p.why = prefs.boost(s.taste, p)
        # position in the site's best-first list, counting only posts that survived the filters:
        # when a site returns all ratings and SFW keeps only some, its best SFW post is still #1
        p.site_rank = st.kept if ranked else None
        p.site_n = st.fetched
        p.tagged = not st.src.keyword
        st.kept += 1
        arrived.append(p)
        if p.missing_tags and not s.relaxed:
            s.partial.append(p)      # a site without one of the tags: shown with the close matches
        else:
            st.buffer.append(p)
    if st.local_tags and st.kept == 0 and st.page > DRY_PAGES:
        st.done = True               # the combination isn't among this site's top posts: stop digging
    if s.mode == "trending":          # rank this site's recent posts by vote speed
        now = time.time()
        st.buffer.sort(key=lambda p: ranking.velocity(p, now), reverse=True)
        for i, p in enumerate(st.buffer):
            p.trend_rank = i + st.taken
    if s.semantic_vec is not None and arrived:
        await semantic.annotate(client, s.semantic_vec, arrived)
    for p in arrived:
        ranking.prepare(p, s.ctx)
    keyf = ranking.key(s.mode, s.ctx)
    st.buffer.sort(key=keyf, reverse=True)


def _start_refills(client: httpx.AsyncClient, s: Session) -> None:
    """Start a page fetch for every site running low (one at a time per site)."""
    for st in s.states:
        if not st.done and st.pending is None and len(st.buffer) < REFILL_BELOW:
            task = asyncio.ensure_future(_refill(client, s, st))
            st.pending = task

            def _clear(t, st=st):
                st.pending = None
                if not t.cancelled():
                    t.exception()             # retrieved: _refill handles its own errors
            task.add_done_callback(_clear)


async def _top_up(client: httpx.AsyncClient, s: Session, timeout: float) -> None:
    """Refill low buffers and wait up to `timeout`; slower sites keep fetching in the
    background and their posts join a later batch instead of holding this one up."""
    _start_refills(client, s)
    pending = [st.pending for st in s.states if st.pending is not None]
    if pending and timeout > 0:
        await asyncio.wait(pending, timeout=timeout)


def _take(s: Session, n: int) -> list[sources.Post]:
    """k-way merge: repeatedly take the best head across all site buffers."""
    keyf = ranking.key(s.mode, s.ctx)
    for st in s.states:       # mirrors found since the last sort can change a post's score
        st.buffer.sort(key=keyf, reverse=True)
    out = []
    while len(out) < n:
        heads = [st for st in s.states if st.buffer]
        if not heads:
            break
        best = max(heads, key=lambda st: keyf(st.buffer[0]))
        out.append(best.buffer.pop(0))
        best.taken += 1
        if not best.buffer and not best.done:
            break        # that site may have better posts on its next page: refill first
    return out


NEAR_DUP_BITS = 5   # max differing bits (of 64) to call two thumbnails the same picture


DEDUPE_WAIT = 3.0     # seconds a batch may wait for near-duplicate checks


def _late_hash(s: Session, p: sources.Post, task: asyncio.Future) -> None:
    """A hash that finished after its batch was sent: remember it for later batches."""
    try:
        h = task.result()
    except BaseException:  # noqa: BLE001 - cancelled or failed: nothing to remember
        return
    if h is not None and 6 <= bin(h).count("1") <= 58:
        s.hashes.append((h, p))


async def _merge_near_duplicates(client: httpx.AsyncClient, s: Session,
                                 posts: list[sources.Post], wait: float = DEDUPE_WAIT) -> list[sources.Post]:
    """Same picture at another size, re-compressed, or lightly edited: fold it into the
    first copy as an 'also on' link. Uses the same cached grid thumbnail the page shows,
    so this costs no extra downloads or decoding."""
    sem = asyncio.Semaphore(12)

    async def hash_of(p):
        url = p.grid_url or p.preview_url
        if not url or not images.allowed_host(url) or p.is_video:
            return None
        async with sem:
            try:
                return await images.thumb_dhash(client, url)
            except Exception:  # noqa: BLE001 - no thumbnail: just keep the post
                return None

    # Don't hold the page hostage to slow image hosts: wait a bounded time, show the rest
    # unchecked, and let their hashing finish in the background (it also warms the thumbnail
    # cache the browser loads from). Late hashes still catch duplicates in later batches.
    tasks = [asyncio.ensure_future(hash_of(p)) for p in posts]
    await asyncio.wait(tasks, timeout=wait)
    for p, t in zip(posts, tasks):
        if not t.done():
            t.add_done_callback(lambda t, p=p: _late_hash(s, p, t))
    hashes = [t.result() if t.done() and not t.cancelled() and not t.exception() else None for t in tasks]
    kept = []
    for p, h in zip(posts, hashes):
        # near-blank images all hash alike: never merge on those
        if h is None or not 6 <= bin(h).count("1") <= 58:
            kept.append(p)
            continue
        twin = next((q for hq, q in s.hashes if images.hamming(h, hq) <= NEAR_DUP_BITS), None)
        if twin is not None:
            twin.also_on.append({"source": p.source, "post_url": p.post_url, "similar": True})
            continue
        s.hashes.append((h, p))
        kept.append(p)
    return kept


async def _batch_posts(client: httpx.AsyncClient, s: Session, budget: float) -> list[sources.Post]:
    start = time.monotonic()
    out: list[sources.Post] = []
    for _ in range(MAX_ROUNDS):
        left = budget - (time.monotonic() - start)
        await _top_up(client, s, max(0.0, left - 0.8))       # keep ~0.8 s for duplicate checks
        out += _take(s, BATCH - len(out))
        if len(out) >= BATCH or s.done or time.monotonic() - start > budget - 0.8:
            break
    if s.dedupe and out:
        left = budget - (time.monotonic() - start)
        out = await _merge_near_duplicates(client, s, out, wait=min(DEDUPE_WAIT, max(0.7, left)))
    # a batch can span several refill rounds: put it in exact order (merged copies also gain a bonus)
    out.sort(key=ranking.key(s.mode, s.ctx), reverse=True)
    return _diversify(s, out)


def _diversify(s: Session, posts: list[sources.Post]) -> list[sources.Post]:
    """Variety without losing the order much: at most ARTIST_MAX cards by one artist in any
    ARTIST_WINDOW (extra ones move a little later, or to the next batch), and variants of one
    picture (parent/child posts) shown once, with the others listed under it."""
    keyf = ranking.key(s.mode, s.ctx)
    pool = sorted(s.carry + posts, key=keyf, reverse=True) if s.carry else posts
    s.carry = []
    out, later = [], []

    def artist(p):
        return p.artists[0].lower() if p.artists else ""

    def allowed(p):
        if s.mode == "newest":             # newest stays strictly by date
            return True
        a = artist(p)
        return not a or s.recent.count(a) < (ARTIST_MAX_CHARACTER if s.char_query else ARTIST_MAX)

    def place(p):
        out.append(p)
        s.recent.append(artist(p))
        if p.family:
            s.families.setdefault(p.family, p)

    for p in pool:
        first = s.families.get(p.family) if p.family else None
        if first is not None and first is not p:
            first.also_on.append({"source": p.source, "post_url": p.post_url, "similar": True})
            continue
        if allowed(p):
            place(p)
            while True:                      # a held-back card may fit again now
                nxt = next((q for q in later if allowed(q)), None)
                if not nxt:
                    break
                later.remove(nxt)
                place(nxt)
        else:
            later.append(p)
    if s.done:
        for p in later:                      # nothing else left: show them after all
            place(p)
    else:
        s.carry = later
    return out


def _spawn_fallback(client: httpx.AsyncClient, s: Session) -> asyncio.Future:
    task = asyncio.ensure_future(_prepare_fallback(client, s))
    task.add_done_callback(lambda t: t.cancelled() or t.exception())   # never an unread error
    return task


async def _prepare_fallback(client: httpx.AsyncClient, s: Session) -> Session:
    fb = await s.fallback_factory()
    fb.seen = s.seen              # never repeat a picture already shown
    fb.hashes = s.hashes
    fb.families = s.families
    fb.recent = s.recent
    _start_refills(client, fb)    # its first pages load while exact results are still coming
    return fb


def _to_json(s: Session, p: sources.Post, close: bool = False) -> dict:
    j = p.to_json()
    j["quality"] = ranking.score(p, s.ctx) if s.mode != "newest" else ranking.quality_legacy(p)
    if s.relaxed:
        j["match_score"], j["missing"] = _match_info(p, s.missing_ok, s.expand)
    if close:
        j["close"] = True
    return j


async def next_batch(client: httpx.AsyncClient, s: Session) -> dict:
    budget = FIRST_BUDGET if s.total == 0 else MORE_BUDGET
    t0 = time.monotonic()
    res = []
    if not s.close_started:
        res = [_to_json(s, p) for p in await _batch_posts(client, s, budget)]
        if s.relaxed:
            res.sort(key=lambda j: (-j["match_score"], -j["quality"]))
    s.total += len(res)
    close_new = False
    want_fb = not s.relaxed and s.total < CLOSE_MIN and s.fallback_factory is not None
    if want_fb and s.fallback_task is None and not s.done:
        # few exact matches so far: get the close-match search ready in the background
        s.fallback_task = _spawn_fallback(client, s)
    # exact matches are all shown: continue the same feed with close matches (partial matches
    # from sites lacking a tag, plus a relaxed search if exact results were few)
    if s.done and not s.relaxed and len(res) < BATCH and (s.partial or want_fb or s.close_started):
        if not s.close_started:
            s.close_started = close_new = True
        close = []
        # first the relaxed search (it checks your other tags on every post, so its best are
        # closer), then posts from sites that simply lack one of the tags
        if want_fb and s.fallback is None:
            if s.fallback_task is None:
                s.fallback_task = _spawn_fallback(client, s)
            try:
                s.fallback = await s.fallback_task
            except Exception:  # noqa: BLE001 - no close-match search this time; partial ones still show
                s.fallback_factory, s.fallback_task = None, None
                want_fb = False
        if want_fb and s.fallback is not None and (not s.fallback.done or s.fallback.carry):
            fb = s.fallback
            left = max(1.5, budget - (time.monotonic() - t0))
            got = [_to_json(fb, p, close=True) for p in await _batch_posts(client, fb, left)]
            fb.total += len(got)
            close += got
        fb_finished = not want_fb or (s.fallback is not None and s.fallback.done and not s.fallback.carry)
        if s.partial and fb_finished and len(res) + len(close) < BATCH:
            s.partial.sort(key=ranking.key(s.mode, s.ctx), reverse=True)
            room = BATCH - len(res) - len(close)
            take, s.partial = s.partial[:room], s.partial[room:]
            for p in take:
                j = _to_json(s, p, close=True)
                j["match_score"], j["missing"] = _match_info(p, s.query, s.expand)
                close.append(j)
        close.sort(key=lambda j: (-j.get("match_score", 0), -j["quality"]))
        res += close
    _start_refills(client, s.fallback if s.close_started and s.fallback else s)   # prefetch the next page
    active = s.fallback if s.close_started and s.fallback else s
    live = [st for st in active.states if not st.needs_key and not (st.done and st.fetched == 0 and not st.error and st.note)]
    answered = [st for st in live if st.fetched or st.done]
    fb_left = want_fb and (s.fallback is None or not s.fallback.done or bool(s.fallback.carry))
    done = s.done and not s.carry and not s.partial and not fb_left
    states = s.states + (s.fallback.states if s.fallback else [])
    return {
        "id": s.id, "results": res, "done": done, "relaxed": s.relaxed, "total": s.total,
        "mode": s.mode, "hidden_low": s.hidden_low + (s.fallback.hidden_low if s.fallback else 0),
        "close_new": close_new, "close_core": s.fallback.core if s.fallback else [],
        "sites_live": len(live), "sites_answered": len(answered),
        "errors": list(dict.fromkeys(st.error for st in states if st.error)),
        "notes": list(dict.fromkeys(st.note for st in states if st.note and not st.needs_key)),
        "needs_key": list(dict.fromkeys(st.src.name for st in states if st.needs_key)),
        "sources": [{"source": st.src.name + (f" ({st.lane})" if st.lane else ""), "query": " ".join(st.server_tags),
                     "local": sorted(st.local_tags), "done": st.done, "error": st.error, "note": st.note,
                     "buffered": len(st.buffer), "fetching": st.pending is not None}
                    for st in s.states],
    }
