"""Plain-language description -> image-board tags.

"mimi (typh) holding a cup"           -> mimi_(typh), holding_cup
"frieren and fern eating"             -> frieren, fern_(sousou_no_frieren), eating   (not fern the plant)
"rem from re zero smiling"            -> rem_(re:zero), smile                         (series implied)
"girl with long silver hair"          -> 1girl, long_hair, grey_hair
"miku no twintails"                   -> hatsune_miku, exclude: twintails
"hatsume miku"                        -> hatsune_miku (did you mean)

How:
1. Exact pass: every phrase of up to 5 words is checked against Danbooru's tag list and
   alias table; the longest existing tags win. "and"/"with"/"no"... are boundaries: only a
   real tag that contains them (black_and_white, no_humans) may cross them.
2. Modifiers before a head noun are spread over it: "long silver hair" -> long_hair, grey_hair.
3. Entity pass: words that aren't tags (names) are resolved to characters, series and
   artists with Danbooru's autocomplete (handles word order and aliases) and "name_(series)"
   lookups, scored by popularity + context (other names/series in the same search).
4. A rare general tag that's really a character in context (fern) becomes the character.
5. A series implied by a character in the search is dropped (it would only narrow results).
6. Typos are fixed by fuzzy matching (reported as "did you mean").
Optional: Claude suggests extra tags when an Anthropic key is set; every suggestion goes
through the same checks, so it can't invent tags.
"""
from __future__ import annotations

import asyncio
import contextvars
import itertools
import json
import math
import re

import httpx

from . import cachefile, characters, config, net, safety, translate

CATEGORY = {0: "general", 1: "artist", 3: "copyright", 4: "character", 5: "meta"}
ENTITY_CATS = ("character", "copyright", "artist")
STOP = {"a", "an", "the", "of", "in", "on", "at", "is", "are", "who", "that", "which", "image", "images",
        "picture", "pictures", "pic", "pics", "art", "artwork", "drawing", "drawings", "showing", "some",
        "any", "every", "all", "me", "show", "find", "her", "his", "their", "its", "by", "from", "nsfw",
        "sfw", "please", "where", "being", "over", "near", "anime", "cozy", "cute", "nice", "beautiful",
        "pretty", "cool", "artist", "artist:", "character", "character:", "series", "fanart", "fan",
        "very", "really", "into", "onto", "while", "like", "looking", "for", "to", "up"}
# Words that separate ideas. Only a real tag containing them may cross them.
BOUNDARY = {"and", "&", "with", "plus", "or", "but", "no", "not", "without", "except"}
NEGATORS = {"no", "not", "without", "except"}
# Everyday words and deprecated tags with no alias on Danbooru.
SYNONYMS = {
    "girl": "1girl", "woman": "1girl", "lady": "1girl", "boy": "1boy", "man": "1boy", "guy": "1boy",
    "girls": "multiple_girls", "women": "multiple_girls", "boys": "multiple_boys", "men": "multiple_boys",
    "silver_hair": "grey_hair", "gray_hair": "grey_hair", "silver_eyes": "grey_eyes", "gray_eyes": "grey_eyes",
    "two_girls": "2girls", "three_girls": "3girls", "two_boys": "2boys", "three_boys": "3boys",
    "alone": "solo", "kiss": "kissing", "selfie": "selfie", "coffee_cup": "cup",
    "room": "indoors", "inside": "indoors", "outside_the_window": "window", "outside_window": "window",
}
# Nouns that adjectives get spread over: "long silver hair" -> long_hair + silver_hair.
HEAD_NOUNS = {"hair", "eyes", "dress", "skirt", "shirt", "hat", "shoes", "boots", "gloves", "jacket",
              "coat", "kimono", "bikini", "swimsuit", "ribbon", "bow", "thighhighs", "pantyhose", "socks",
              "scarf", "cape", "sweater", "hoodie", "wings", "ears", "tail", "horns", "background",
              "sky", "nails", "lips", "headwear", "shorts", "pants", "leotard", "apron"}
_TOKEN = re.compile(r"\([^)]*\)|[^\s,()]+")
_H = {"User-Agent": config.USER_AGENT}
_DB = "https://danbooru.donmai.us"

_tagcache = cachefile.Store("tags")                       # name -> info | None
# Network lookups one description may cost (cached answers are free). Keeps gibberish or a
# pasted paragraph from turning into hundreds of requests and a long wait.
LOOKUP_BUDGET = 24
MAX_WORDS = 30
_budget: contextvars.ContextVar = contextvars.ContextVar("tag_lookup_budget", default=None)


def _spent() -> bool:
    b = _budget.get()
    return b is not None and b[0] >= LOOKUP_BUDGET
_accache = cachefile.Store("tag_search", miss_ttl=86400)  # autocomplete / name_(*) / fuzzy results


def _norm(t: str) -> str:
    return t.strip().lower().replace(" ", "_")


def _info(t: dict) -> dict:
    return {"name": t["name"], "count": t.get("post_count") or 0, "category": CATEGORY.get(t.get("category", 0), "general")}


async def _get_json(client: httpx.AsyncClient, path: str, params: dict):
    """Danbooru JSON through the polite layer (pacing, Retry-After). None on failure."""
    b = _budget.get()
    if b is not None:
        b[0] += 1
    try:
        r = await net.get(client, _DB + path, params=params, headers=_H, timeout=15)
        if r.status_code != 200:
            return None
        return r.json()
    except (httpx.HTTPError, ValueError):
        return None


# ------------------------------------------------------------------ lookups

async def lookup(client: httpx.AsyncClient, names: list[str]) -> dict[str, dict]:
    """name -> {name, count, category}; follows aliases (holding_mug -> holding_cup)."""
    asked: dict[str, list[str]] = {}
    for x in names:
        if x and x.strip():
            n = _norm(x)
            asked.setdefault(SYNONYMS.get(n, n), []).append(n)
    out, todo = {}, []
    for n in asked:
        ok, v = _tagcache.get(n)
        if ok:
            if v:
                out[n] = v
        else:
            todo.append(n)
    for i in range(0, len(todo), 40):
        chunk = todo[i:i + 40]
        found_l, alias_l = await asyncio.gather(
            _get_json(client, "/tags.json", {"search[name_comma]": ",".join(chunk), "search[hide_empty]": "true",
                                             "only": "name,post_count,category", "limit": 100}),
            _get_json(client, "/tag_aliases.json", {"search[antecedent_name_comma]": ",".join(chunk),
                                                    "search[status]": "active", "limit": 100}))
        if found_l is None or alias_l is None:
            continue                     # offline / rate limited: leave uncached, try next time
        found = {t["name"]: t for t in found_l}
        aliases = {a["antecedent_name"]: a["consequent_name"] for a in alias_l}
        need = sorted({c for c in aliases.values() if c not in found})
        if need:
            more = await _get_json(client, "/tags.json", {"search[name_comma]": ",".join(need[:100]),
                                                         "only": "name,post_count,category", "limit": 100})
            found.update({t["name"]: t for t in more or []})
        for n in chunk:
            t = found.get(aliases.get(n, n))
            info = _info(t) if t and t.get("post_count", 0) > 0 else None
            _tagcache.put(n, info)
            if info:
                out[n] = info
    final = {}
    for real, originals in asked.items():
        if real in out:
            for o in originals:
                final[o] = out[real]
    return final


async def _autocomplete(client, q: str, limit: int = 10) -> list[dict]:
    key = f"ac2|{q}|{limit}"
    ok, v = _accache.get(key)
    if ok:
        return v or []
    data = await _get_json(client, "/autocomplete.json",
                           {"search[query]": q, "search[type]": "tag_query", "limit": limit})
    if data is None:
        return []
    out = [{**_info({"name": x["value"], "post_count": x.get("post_count"), "category": x.get("category", 0)}),
            "antecedent": x.get("antecedent") or "", "fixed": x.get("type") == "tag-autocorrect"}
           for x in data if str(x.get("type", "")).startswith("tag") and x.get("value")]
    _accache.put(key, out)
    return out


async def _qualified(client, base: str, star_only: bool = False) -> list[dict]:
    """Tags named base_(something): rem -> rem_(re:zero), rem_(death_note)...
    star_only: `base` already includes the start of the qualifier (mimi_(typh -> mimi_(typh)."""
    key = f"q|{base}|{star_only}"
    ok, v = _accache.get(key)
    if ok:
        return v or []
    data = await _get_json(client, "/tags.json", {
        "search[name_matches]": f"{base}*" if star_only else f"{base}_(*", "search[order]": "count",
        "search[hide_empty]": "true",
        "only": "name,post_count,category", "limit": 10})
    if data is None:
        return []
    out = [_info(t) for t in data]
    _accache.put(key, out)
    return out


async def _fuzzy(client, name: str) -> list[dict]:
    key = f"f|{name}"
    ok, v = _accache.get(key)
    if ok:
        return v or []
    data = await _get_json(client, "/tags.json", {
        "search[fuzzy_name_matches]": name, "search[order]": "similarity", "search[hide_empty]": "true",
        "only": "name,post_count,category", "limit": 5})
    if data is None:
        return []
    out = [_info(t) for t in data if (t.get("post_count") or 0) > 0]
    _accache.put(key, out)
    return out


async def suggest(client: httpx.AsyncClient, word: str, limit: int = 5) -> list[dict]:
    """Suggestions for a word that isn't a tag: autocomplete, then typo matches."""
    out = [{"name": t["name"], "count": t["count"], "category": t["category"]}
           for t in (await _autocomplete(client, _norm(word), max(limit, 5)))[:limit]]
    if len(out) < 2 and len(word) >= 4:
        have = {t["name"] for t in out}
        out += [t for t in await _fuzzy(client, _norm(word)) if t["name"] not in have][:limit - len(out)]
    return out


async def related(client: httpx.AsyncClient, tags: list[str], category: str = "general", limit: int = 12) -> list[dict]:
    """Tags that often appear with these ones (Danbooru related tags), most related first."""
    cat = {"general": 0, "character": 4, "copyright": 3, "artist": 1}.get(category, 0)
    query = " ".join(tags[:2])
    key = f"r2|{query}|{cat}"
    ok, v = _accache.get(key)
    if not ok:
        data = await _get_json(client, "/related_tag.json", {"query": query, "category": cat, "limit": 80})
        if data is None:
            return []
        v = [{**_info(x["tag"]), "sim": round(x.get("cosine_similarity") or 0, 3),
              "freq": round(x.get("frequency") or 0, 3)}
             for x in data.get("related_tags") or [] if x.get("tag")]
        _accache.put(key, v)
    skip = set(tags)
    return [t for t in v or [] if t["name"] not in skip][:limit]


# ----------------------------------------------------------------- helpers

def _split_name(name: str) -> tuple[list[str], list[str]]:
    """kafka_(honkai:_star_rail) -> (["kafka"], ["honkai", "star", "rail"])."""
    m = re.match(r"^(.*?)(?:_\((.*)\))?$", name)
    base, qual = (m.group(1), m.group(2) or "") if m else (name, "")
    words = lambda s: [w for w in re.split(r"[_\s:!.\-]+", s.lower()) if w]
    return words(base), words(qual)


def _edit(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _fits(span: list[str], cand: dict) -> int:
    """How well span words name the candidate: 2 = the base name (any word order),
    1 = base + series words ("kafka honkai"), 0 = no fit."""
    base, qual = _split_name(cand["name"])
    alt_base = _split_name(cand.get("antecedent") or "")[0]
    s = set(span)
    if not (s & set(base) or s & set(alt_base)):
        return 0
    if s <= set(base) or (alt_base and s <= set(alt_base)):
        return 2
    if s <= set(base) | set(qual):
        return 1
    return 0


def _fully_named(span: list[str], cand: dict) -> bool:
    """Every word of the name and its qualifier typed: "mimi typh" for mimi_(typh)."""
    base, qual = _split_name(cand["name"])
    return bool(qual) and set(span) == set(base) | set(qual)


def _context_words(text_words: set[str], chosen: list[dict]) -> set[str]:
    out = set(text_words)
    for t in chosen:
        if t["category"] == "copyright":
            out |= set(_split_name(t["name"])[0])
    return out


def _score(cand: dict, span: list[str], ctx: set[str], fit: int) -> float:
    base, qual = _split_name(cand["name"])
    s = math.log10(max(cand["count"], 1))
    if set(base) == set(span):
        s += 1.0                                  # names exactly what was typed
    if fit == 1:
        s += 0.5
    if _fully_named(span, cand):
        s += 1.5                                  # typed the whole qualified name
    if qual and (set(qual) & (ctx - set(span))):
        s += 2.0                                  # its series is mentioned elsewhere in the search
    return s


# ---------------------------------------------------------------- entities

async def _resolve_span(client, span: list[str], ctx: set[str], cosplay: bool) -> tuple[dict | None, list[dict]]:
    """Best character/series/artist for these words, plus close alternatives."""
    q = " ".join(span)
    cands = {c["name"]: c for c in await _autocomplete(client, q)}
    if len(span) == 1:
        for c in await _qualified(client, span[0]):
            cands.setdefault(c["name"], c)
    elif len(span) == 2:                 # "mimi typh" -> mimi_(typh)
        for c in await _qualified(client, f"{span[0]}_({span[1]}", star_only=True):
            cands.setdefault(c["name"], c)
    scored = []
    for c in cands.values():
        if c["category"] not in ENTITY_CATS:
            continue
        if c["count"] < 20 and not _fully_named(span, c):
            continue
        if not cosplay and "cosplay" in c["name"]:
            continue
        fit = _fits(span, c)
        if fit:
            scored.append((_score(c, span, ctx, fit), c))
    scored.sort(key=lambda x: -x[0])
    if not scored:
        return None, []
    scored = [(sc, {**c, "_s": round(sc, 3)}) for sc, c in scored]
    best_s, best = scored[0]
    base = _split_name(best["name"])[0]
    if not (set(base) == set(span) or _fully_named(span, best) or best["count"] >= 500):
        return None, [c for _, c in scored[:4]]
    alts = [c for sc, c in scored[1:4] if sc >= best_s - 1.5]
    return best, alts


async def _resolve_typo(client, span: list[str]) -> dict | None:
    """'hatsume miku' -> hatsune_miku, when the fix is small and the tag is popular."""
    joined = "_".join(span)
    if len(joined) < 4:
        return None
    for c in await _fuzzy(client, joined):
        if c["count"] >= 1000 and _edit(joined, c["name"]) <= max(1, len(joined) // 6):
            return c
    return None


async def _series(client, character: str) -> str | None:
    return await translate._series_of(client, character)


# --------------------------------------------------------------- main pass

def _stems(w: str) -> list[str]:
    """Base forms for adjectives typed instead of the tag's noun: rainy -> rain,
    cloudy -> cloud, sunny -> sun, starry -> star."""
    out = []
    if len(w) > 4 and w.endswith("y") and not w.endswith("ey"):
        out.append(w[:-1])
        if len(w) > 5 and w[-2] == w[-3]:
            out.append(w[:-2])                 # sunny -> sun, starry -> star
    return out


def _variants(toks: list[str]) -> list[str]:
    """Tag spellings for a run of words. A stop-word-stripped variant is only allowed when
    no boundary word ("and", "with", "no"...) was stripped: "asuka and rei" must not
    become asuka_rei, but "holding a cup" may become holding_cup."""
    low = [t.lower() for t in toks]
    out = []
    full = "_".join(low)
    out.append(full)
    if len(low[-1]) > 3 and low[-1].endswith("s") and not low[-1].startswith("("):
        out.append("_".join(low[:-1] + [low[-1][:-1]]))
    if not any(t in BOUNDARY for t in low[1:]):
        kept = [t for t in low if t not in STOP]
        if kept and kept != low:
            k = "_".join(kept)
            if k not in out:
                out.append(k)
    return out


async def interpret_rules(client: httpx.AsyncClient, text: str, nsfw: bool = False) -> dict:
    token = _budget.set([0])
    try:
        return await _interpret_rules(client, text, nsfw)
    finally:
        _budget.reset(token)


async def _interpret_rules(client: httpx.AsyncClient, text: str, nsfw: bool) -> dict:
    segments = [s for s in re.split(r"[,;]+", text[:400]) if s.strip()]
    seg_tokens, n_words = [], 0
    for s in segments:
        toks = []
        for t in _TOKEN.findall(s):
            if not re.search(r"[^\W_]", t):
                continue                           # punctuation only ("!!!", "-", "...")
            if t.startswith("-"):
                toks += ["not", t.lstrip("-")]     # "-hat" / "--hat" = "not hat"
            else:
                toks.append(t)
        toks = toks[:max(0, MAX_WORDS - n_words)]
        n_words += len(toks)
        if toks:
            seg_tokens.append(toks)
    # character presets (Mimi (Typh)): their typed names become the canonical tag, checked below
    bare = str(config.load().get("preset_bare_name", "1")) == "1"
    seg_tokens, preset_hits = characters.collapse(seg_tokens, bare=bare)
    words_all = {t.lower().strip("()") for toks in seg_tokens for t in toks}
    cosplay = "cosplay" in words_all

    # every phrase (and modifier+noun pair) worth checking, in one batched lookup
    candidates = set()
    for toks in seg_tokens:
        for i in range(len(toks)):
            for n in range(1, 6):
                if i + n <= len(toks):
                    part = toks[i:i + n]
                    if part[0].startswith("(") or (n == 1 and part[0].lower() in STOP):
                        continue
                    candidates.update(_variants(part))
            low = toks[i].lower()
            if low in HEAD_NOUNS:
                for j in range(max(0, i - 3), i):
                    if toks[j].lower() not in STOP | BOUNDARY:
                        candidates.add(f"{toks[j].lower()}_{low}")
            if len(low) > 3 and low.endswith("s"):
                candidates.add(low[:-1])
            candidates.update(_stems(low))
    found = await lookup(client, sorted(candidates))
    for h in preset_hits:
        if h["tag"] not in found:      # tag list unreachable: keep her, but say it wasn't verified
            found[h["tag"]] = {"name": h["tag"], "count": 0, "category": "character", "verified": False}

    # ---- pass 1: exact tags, attribute spreading, negation markers
    items: list[dict] = []          # {kind: tag|unk|neg|cut, ...}
    for toks in seg_tokens:
        low = [t.lower() for t in toks]
        i = 0
        while i < len(toks):
            w = low[i]
            hit = None
            for n in range(min(5, len(toks) - i), 0, -1):
                part = toks[i:i + n]
                if part[0].startswith("(") or (n == 1 and w in STOP):
                    break
                if n == 1 and w in BOUNDARY:
                    break
                if n > 1 and w in BOUNDARY and "_".join(low[i:i + n]) not in found:
                    continue                       # "no_humans" yes, "no twintails" no
                if n == 1:
                    # spread modifiers: "long silver hair" -> long_hair (then silver hair)
                    k = next((k for k in range(i + 1, min(len(toks), i + 4)) if low[k] in HEAD_NOUNS), None)
                    if k and all(low[m] not in STOP | BOUNDARY for m in range(i, k)):
                        pair = f"{w}_{low[k]}"
                        if pair in found and "_".join(low[i:k + 1]) not in found:
                            hit = (1, found[pair], " ".join(toks[i:k + 1]))
                            break
                for v in _variants(part):
                    if v in found:
                        hit = (n, found[v], " ".join(part))
                        break
                if hit:
                    break
            if hit:
                n, info, phrase = hit
                weak = n == 1 and ((info["category"] == "artist" and info["count"] < 5000)
                                   or (info["category"] == "general" and info["count"] < 20000)
                                   or (info["category"] == "character" and info["count"] < 300))
                items.append({"kind": "tag", "info": info, "from": phrase, "weak": weak, "words": low[i:i + n]})
                i += n
                continue
            if w in NEGATORS:
                items.append({"kind": "neg", "word": toks[i]})
            elif w in BOUNDARY:
                items.append({"kind": "cut"})
            elif w not in STOP and not toks[i].startswith("("):
                single = (w[:-1] if len(w) > 3 and w.endswith("s") and w[:-1] in found
                          else next((x for x in _stems(w) if x in found and found[x]["category"] == "general"), None))
                if single:
                    items.append({"kind": "tag", "info": found[single], "from": toks[i], "weak": False, "words": [w]})
                else:
                    items.append({"kind": "unk", "word": toks[i]})
            i += 1
        items.append({"kind": "cut"})

    # ---- pass 2: names. Runs of unknown words (plus weak single-word tags next to them,
    # e.g. "marin kitagawa" where "kitagawa" alone is an artist) become characters/series.
    chosen_entities: list[dict] = [it["info"] for it in items if it["kind"] == "tag"
                                   and it["info"]["category"] in ENTITY_CATS and not it["weak"]]
    did_you_mean: list[dict] = []
    i = 0
    while i < len(items):
        if items[i]["kind"] not in ("unk", "tag") or (items[i]["kind"] == "tag" and not items[i]["weak"]):
            i += 1
            continue
        j = i
        while j < len(items) and (items[j]["kind"] == "unk" or (items[j]["kind"] == "tag" and items[j]["weak"])):
            j += 1
        run = items[i:j]
        if not any(it["kind"] == "unk" for it in run):
            i = j
            continue
        words = []
        owner = []          # item index for each word
        for k, it in enumerate(run):
            ws = [it["word"].lower()] if it["kind"] == "unk" else it["words"]
            words += ws
            owner += [k] * len(ws)
        resolved = [None] * len(run)
        p = 0
        while p < len(words):
            got = None
            if _spent():
                break                                   # out of lookups: the rest stays unmatched
            for n in range(min(4, len(words) - p), 0, -1):
                span = words[p:p + n]
                best, alts = await _resolve_span(client, span, _context_words(words_all, chosen_entities), cosplay)
                if best:
                    got = (n, best, alts)
                    if best.get("fixed"):          # Danbooru corrected a typo
                        did_you_mean.append({"from": " ".join(span), "to": best["name"]})
                    break
            if not got:      # nothing by name: maybe a typo ("hatsume miku")
                for n in (2, 1):
                    span = words[p:p + n]
                    if len(span) != n or (n == 1 and len(span[0]) < 5):
                        continue
                    best = await _resolve_typo(client, span)
                    if best:
                        did_you_mean.append({"from": " ".join(span), "to": best["name"]})
                        got = (n, best, [])
                        break
            if got:
                n, best, alts = got
                ks = sorted(set(owner[p:p + n]))
                # a weak word only joins a name if the name used an unknown word too
                if all(run[k]["kind"] == "tag" for k in ks):
                    p += 1
                    continue
                resolved[ks[0]] = {"kind": "tag", "info": best, "from": " ".join(words[p:p + n]), "weak": False,
                                   "alts": alts}
                for k in ks[1:]:
                    resolved[k] = {"kind": "drop"}
                chosen_entities.append(best)
                p += n
            else:
                p += 1
        for k, it in enumerate(run):
            if resolved[k] is not None:
                items[i + k] = resolved[k]
        i = j
    items = [it for it in items if it["kind"] != "drop"]

    # ---- pass 3: a rare general word that's really a character here (fern -> Fern)
    wants_artist = bool(words_all & {"artist", "artist:", "by"})
    for it in items:
        if it["kind"] != "tag" or not it.get("weak") or _spent():
            continue
        if it["info"]["category"] not in ("general", "artist") or (it["info"]["category"] == "artist" and wants_artist):
            continue
        span = it["words"]
        ctx = _context_words(words_all, chosen_entities)
        best, _ = await _resolve_span(client, span, ctx, cosplay)
        if best and set(span) <= set(_split_name(best["name"])[0]):
            exact_base = set(_split_name(best["name"])[0]) == set(span)
            in_context = exact_base and _score(best, span, ctx, 2) - math.log10(max(best["count"], 1)) >= 3.0
            if best["count"] >= 3 * it["info"]["count"] or in_context:
                it["alts"] = [it["info"]]
                it["info"] = best
                chosen_entities.append(best)

    # ---- pass 4: ambiguous names in multi-name searches: choose the combination whose
    # characters share a series ("asuka and rei" -> both from Evangelion, not rei_(pokemon))
    chars = [it for it in items if it["kind"] == "tag" and it["info"]["category"] == "character"]
    copyrights = {it["info"]["name"] for it in items if it["kind"] == "tag" and it["info"]["category"] == "copyright"}
    if len(chars) + len(copyrights) >= 2 and any(it.get("alts") for it in chars) and not _spent():
        options, ambiguous = [], 0
        for it in chars:
            own = it["info"].get("_s", math.log10(max(it["info"]["count"], 1)) + 1)
            opts = [(own, it["info"])]
            if ambiguous < 5:                      # at most 4^5 combinations
                more = [(a.get("_s", 0), a) for a in it.get("alts") or [] if a["category"] == "character"]
                if more:
                    ambiguous += 1
                    opts += more
            options.append(opts[:4])
        series = {}
        for opts in options:
            for _, c in opts:
                if c["name"] not in series:
                    series[c["name"]] = await _series(client, c["name"])
        best_combo, best_val = None, -1e9
        for combo in itertools.product(*options):
            val = sum(sc for sc, _ in combo)
            ss = [series.get(c["name"]) for _, c in combo]
            val += 2 * sum(1 for x in range(len(ss)) for y in range(x + 1, len(ss)) if ss[x] and ss[x] == ss[y])
            val += 2 * sum(1 for x in ss if x and x in copyrights)
            if val > best_val:
                best_combo, best_val = combo, val
        for it, (_, c) in zip(chars, best_combo):
            if c["name"] != it["info"]["name"]:
                it["alts"] = [it["info"]] + [a for a in it.get("alts") or [] if a["name"] != c["name"]]
                it["info"] = c

    # ---- pass 5: negation applies to the next tag; collect results
    tags, exclude, unmatched = [], [], []
    negate = False
    for it in items:
        k = it["kind"]
        if k == "neg":
            negate = True
            continue
        if k == "cut":
            negate = False                       # "no" never reaches past a comma or "and"
            continue
        if k == "unk":
            negate = False
            w = it["word"].strip("()")
            if len(w) >= 2:
                sugg = await suggest(client, w.lower()) if len(unmatched) < 4 and not _spent() else []
                unmatched.append({"word": it["word"], "suggestions": sugg})
            continue
        info = {k: v for k, v in it["info"].items() if not k.startswith("_") and k not in ("antecedent", "fixed")}
        entry = {**info, "from": it["from"]}
        if it.get("alts"):
            entry["alternatives"] = [{"name": a["name"], "count": a["count"], "category": a["category"]}
                                     for a in it["alts"] if a["name"] != info["name"]][:3]
        target = exclude if negate else tags
        negate = False
        if all(t["name"] != info["name"] for t in target):
            target.append(entry)

    # ---- pass 6: drop a series that a character in the search already implies
    implied = []
    chars = [t for t in tags if t["category"] == "character"]
    for t in [t for t in tags if t["category"] == "copyright"]:
        cw = set(_split_name(t["name"])[0])
        for c in chars:
            qual = set(_split_name(c["name"])[1])
            ser = await _series(client, c["name"])
            sw = set(_split_name(ser)[0]) if ser else set()
            if (qual and (qual <= cw | {"series"} or cw <= qual)) or ser == t["name"] or (sw and cw <= sw):
                implied.append({"name": t["name"], "by": c["name"]})
                break
    if implied:
        gone = {x["name"] for x in implied}
        tags = [t for t in tags if t["name"] not in gone]

    # a tag you asked for wins over the same tag excluded ("frieren -frieren")
    wanted = {t["name"] for t in tags}
    exclude = [e for e in exclude if e["name"] not in wanted]

    # ---- safety: resolved names (and their alternatives) are checked, not just the typed words
    def ok(name):
        try:
            safety.check_query(name.replace("_", " "), nsfw)
            return True
        except safety.Blocked:
            return False
    removed = [t["name"] for t in tags if not ok(t["name"])]
    tags = [t for t in tags if ok(t["name"])]
    for t in tags:
        if t.get("alternatives"):
            t["alternatives"] = [a for a in t["alternatives"] if ok(a["name"])]
    used = [h for h in preset_hits if any(t["name"] == h["tag"] for t in tags)]
    for h in used:
        pre = characters.get(h["preset"])
        entry = next(t for t in tags if t["name"] == h["tag"])
        if h["kind"] == "bare" and not _spent():
            # a lone first name: she is the default meaning, other characters with that name stay one click away
            others = [c for c in await _qualified(client, pre.bare[0]) if characters.other_same_name(pre, c["name"])
                      and c["category"] == "character" and ok(c["name"])]
            entry["alternatives"] = [{"name": c["name"], "count": c["count"], "category": c["category"]}
                                     for c in others][:3]
    return {"tags": tags, "exclude": exclude, "unmatched": unmatched, "implied": implied,
            "did_you_mean": did_you_mean, "removed": removed, "engine": "rules",
            "presets": [{"preset": h["preset"], "tag": h["tag"], "kind": h["kind"], "from": h["from"]} for h in used]}


async def interpret_claude(client: httpx.AsyncClient, text: str, api_key: str) -> list[str]:
    """Extra tag ideas from Claude (validated by the caller). Empty on any problem."""
    if not api_key:
        return []
    try:
        import anthropic
        ac = anthropic.AsyncAnthropic(api_key=api_key)
        resp = await ac.beta.messages.create(
            model="claude-opus-5-5", max_tokens=2000,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": {
                "type": "object", "additionalProperties": False, "required": ["tags"],
                "properties": {"tags": {"type": "array", "items": {"type": "string"}}}}}},
            system=("Convert an image search description into Danbooru tags (lowercase, underscores, "
                    "character tags with their series/artist qualifier in parentheses, e.g. "
                    "mimi_(typh)). Use only tags you are confident exist. At most 8 tags. "
                    "Never output tags about minors."),
            messages=[{"role": "user", "content": text}])
        if resp.stop_reason in ("refusal", "max_tokens"):
            return []
        block = next(b for b in resp.content if b.type == "text")
        return [_norm(t) for t in json.loads(block.text).get("tags", [])][:8]
    except Exception:  # noqa: BLE001 - optional helper; rules still work
        return []


async def interpret(client: httpx.AsyncClient, text: str, api_key: str = "", nsfw: bool = False) -> dict:
    res = await interpret_rules(client, text, nsfw)
    extra = await interpret_claude(client, text, api_key)
    if extra:
        valid = await lookup(client, extra)
        have = {t["name"] for t in res["tags"]} | {x["name"] for x in res["implied"]} | \
               {t["name"] for t in res["exclude"]}
        for name in extra:
            info = valid.get(name)
            if not info:          # near-miss name from Claude: resolve it like typed words
                best, _ = await _resolve_span(client, _split_name(name)[0], set(), "cosplay" in text.lower())
                info = best
            if info and info["name"] not in have:
                try:
                    safety.check_query(info["name"].replace("_", " "), nsfw)
                except safety.Blocked:
                    continue
                res["tags"].append({**info, "from": "AI suggestion"})
                have.add(info["name"])
        res["engine"] = "rules+claude"
    return res
