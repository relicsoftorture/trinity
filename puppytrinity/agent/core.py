"""The search agent: understands a request, runs real searches, checks every result against
what was asked (size, shape, only those characters...), loosens its own filters if too little
fits, and remembers the conversation for follow-ups ("darker", "phone version", "more like #2").

Understanding uses the local model when it's installed (see brain.py); without it, plain-word
rules do the same job for most requests. Searching always goes through the app's own engine,
so every safety rule and site setting applies unchanged.
"""
from __future__ import annotations

import asyncio
import copy
import re
import time
import uuid

from .. import safety
from . import brain

PURPOSES = {
    "desktop wallpaper": {"min_w": 1920, "ar": (1.45, 2.45)},
    "phone wallpaper": {"min_w": 1000, "min_h": 1700, "ar": (0.40, 0.72)},
    "avatar": {"min_w": 500, "ar": (0.75, 1.34)},
    "banner": {"min_w": 1500, "ar": (2.4, 6.0)},
    "any": {},
}
RES = {"any": 0, "1080p": 1920, "1440p": 2560, "4k": 3840}
CROWD = {"group_picture", "everyone", "crowd", "6+girls", "6+boys", "multiple_others", "group", "group_shot",
         "ensemble", "large_group"}
_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
_COUNT_WORDS = {"solo": 1, "duo": 2, "pair": 2, "trio": 3, "quartet": 4}
WHAT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["subject", "add", "avoid"],
    "properties": {
        "subject": {"type": "string"},
        "add": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
        "avoid": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
    },
}
SYSTEM = (
    "You read requests for an anime/art image finder and say WHAT to look for. subject: the characters, series, "
    "artists or things to find, short, in the user's words (fix obvious typos). add: extra details they want "
    "(outfit, place, activity, mood, colours), as short words. avoid: only things they explicitly don't want. "
    "Ignore size, format, sorting and politeness words (wallpaper, 4k, phone, newest, please). When a current "
    "search is given, return the updated search: keep its subject unless the user names a new one.")
EXAMPLES = [
    ("find me a rem and ram wallpaper for my 1440p monitor, no swimsuits",
     {"subject": "rem and ram", "add": [], "avoid": ["swimsuit"]}),
    ("Current search: subject='frieren', add=[], avoid=[]\nUser: darker ones, at night please",
     {"subject": "frieren", "add": ["dark", "night"], "avoid": []}),
    ("i want cozy pics of marin kitagawa cooking, nothing with other people in it",
     {"subject": "marin kitagawa", "add": ["cooking", "cozy"], "avoid": ["other people"]}),
]


def default_plan() -> dict:
    return {"intent": "new", "subject": "", "add": [], "avoid": [], "purpose": "any", "min_resolution": "any",
            "orientation": "any", "only_them": False, "sort": "best", "count": 8, "pick": 0}


# ------------------------------------------------------------------ understanding: rules

_ORD = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5,
        "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "7th": 7, "eighth": 8, "8th": 8, "last": -1}
_FILLER = re.compile(
    r"\b(can you|could you|would you|please|pls|plz|find|show|get|give|search( for)?|look(ing)? for|i want|i'?d like|"
    r"i need|me|some|any|a few|a couple( of)?|good|nice|cool|great|best|pictures?|pics?|images?|art(works?)?|"
    r"wallpapers?|backgrounds?|desktop|monitor|screen|for|my|of|the|an?|with|that|which|is|are|ones?|in|using|"
    r"could|would|you|get|as|stuff|things?|from|this week|kind of|sort of|like|uhh?|umm?|hey|hi|thanks?|"
    r"this app|high (res|resolution|quality)|hd|uhd|resolution|quality|version|instead|now|also|just|only|"
    r"phone|mobile|iphone|android|lock ?screen|pfp|avatar|icon|profile (pic|picture)|banner|header|vertical|"
    r"horizontal|landscape|portrait|square|newest|latest|recent|new|trending|popular)\b", re.I)


_PRONOUNS = re.compile(r"\b(her|him|them|they|she|he|it|those|these|that one|this one|ones?)\b")
_REFINE_CUE = re.compile(r"^(make (them|it|her|him|those)|but\b|now (make|in|with|at|during)|in |with |at |during |"
                         r"darker|brighter|lighter|moodier|cuter|more |less |same |something |"
                         r"(the )?(ones?|those|these) (with|in|that|where|wearing|without))")
_FORMAT = ("purpose", "min_resolution", "orientation", "only_them", "sort", "count")


def plan_rules(text: str, prev: dict | None) -> dict:
    t = text.lower().strip()
    m_more = re.fullmatch(r"(show |give |find )?(me )?(some |a few )?(more|others|another (batch|page)|next( page)?)"
                          r"( (please|pls|of (those|these|them)))?[.!]?", t)
    m_sim = re.search(r"\b(more like|similar to|same (?:style|vibe) as|like)\s+(the\s+)?(#\s*|number\s+|no\.?\s*)?"
                      r"(\d+|" + "|".join(_ORD) + r")(?:st|nd|rd|th)?(\s+one)?\b", t)
    if m_sim and m_sim.group(1) == "like" and not (m_sim.group(2) or m_sim.group(3) or m_sim.group(5)
                                                   or not m_sim.group(4).isdigit()):
        m_sim = None                                 # "like 5 of them" is a count, not "like #5"
    if prev and m_more:
        return {**copy.deepcopy(prev), "intent": "more"}
    if prev and m_sim:
        n = m_sim.group(4)
        return {**copy.deepcopy(prev), "intent": "similar", "pick": int(n) if n.isdigit() else _ORD[n]}
    said: dict = {}                                    # only what this message says
    if re.search(r"\b(phone|mobile|iphone|android|lock ?screen|vertical wallpaper)\b", t):
        said.update(purpose="phone wallpaper", orientation="portrait")
    elif re.search(r"\b(wallpapers?|backgrounds?|desktop|monitor)\b", t):
        said.update(purpose="desktop wallpaper", orientation="landscape")
    elif re.search(r"\b(pfp|avatar|icon|profile (pic|picture))\b", t):
        said.update(purpose="avatar", orientation="square")
    elif re.search(r"\b(banner|header)\b", t):
        said["purpose"] = "banner"
    if re.search(r"\b(4k|2160p|uhd)\b", t):
        said["min_resolution"] = "4k"
    elif re.search(r"\b(1440p?|2k|qhd)\b", t):
        said["min_resolution"] = "1440p"
    elif re.search(r"\b(1080p?|full ?hd|fhd)\b", t):
        said["min_resolution"] = "1080p"
    if "purpose" not in said:
        if re.search(r"\b(portrait|vertical|tall)\b", t):
            said["orientation"] = "portrait"
        elif re.search(r"\b(landscape|horizontal|wide)\b", t):
            said["orientation"] = "landscape"
    if re.search(r"\b(newest|latest|recent|brand new|new (ones|stuff|pics|pictures|art|images|posts|uploads))\b", t):
        said["sort"] = "newest"
    elif re.search(r"\b(trending|popular (right )?now|this week)\b", t):
        said["sort"] = "trending"
    m = re.search(r"\b(\d{1,2})\b(?!\s*(p\b|k\b|fps|s\b|sec|x\d))", t)
    if m and 1 <= int(m.group(1)) <= 24:
        said["count"] = int(m.group(1))
    if re.search(r"\b(just|only|solo|alone|by (her|him)self|no one else|nobody else)\b", t) or \
            said.get("purpose") in ("desktop wallpaper", "phone wallpaper", "avatar"):
        said["only_them"] = True
    neg = r"\b(?:no|without|not|exclude|minus|except)\s+(?:any\s+|the\s+)?([a-z][\w' -]{1,30}?)(?=,|\.|;| and | but | or |$)"
    avoid = [a.strip() for a in re.findall(neg, t)]
    rest = re.sub(neg, " ", t)
    if m:
        rest = rest[:m.start()] + " " + rest[m.end():] if m.start() < len(rest) and rest[m.start():m.end()] == m.group(0) \
            else re.sub(rf"\b{m.group(1)}\b", " ", rest, count=1)
    rest = re.sub(r"\b\d{3,4}p\b|\b[24]k\b", " ", rest)
    words = re.sub(r"\s+", " ", _FILLER.sub(" ", rest)).strip(" ,.!?")
    words = re.sub(r"^(and|but|or)\b|\b(and|but|or)$", "", words).strip(" ,")
    subject_words = _PRONOUNS.sub(" ", words).strip(" ,")
    if prev and (not subject_words or _REFINE_CUE.match(t)):
        plan = copy.deepcopy(prev)
        plan.update(said, intent="refine")
        extra = [w.strip() for w in re.split(r",| and ", subject_words) if w.strip()]
        plan["add"] = list(dict.fromkeys(plan["add"] + [_mood(w) for w in extra]))[:6]
        plan["avoid"] = list(dict.fromkeys(plan["avoid"] + avoid))[:6]
        return plan
    plan = default_plan()
    if prev and re.match(r"^(now|same|also|and|ok(ay)?,? now)\b", t):    # "now Ram": same format, new subject
        plan.update({k: prev[k] for k in _FORMAT})
    plan.update(said, intent="new", subject=subject_words, add=[], avoid=list(dict.fromkeys(avoid))[:6])
    return plan


def _mood(w: str) -> str:
    """'darker' -> 'dark', 'brighter' -> 'bright', 'more colourful' -> 'colorful'."""
    w = re.sub(r"^(more|a bit|slightly|much)\s+", "", w)
    return {"darker": "dark", "brighter": "bright", "lighter": "bright", "cuter": "cute", "moodier": "dark",
            "colourful": "colorful", "more colourful": "colorful", "sadder": "sad", "happier": "smile"}.get(w, w)


# ------------------------------------------------------------------ understanding: model

def _words(x: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", x.lower()) if len(w) > 2}


def what_model(text: str, plan: dict, prev: dict | None) -> dict | None:
    """The model reads WHAT to find (subject / add / avoid); the rules have already read the
    format (wallpaper, 4k, newest, how many) and whether this is a new search or a tweak."""
    refine = plan["intent"] == "refine" and prev
    user = (f"Current search: subject='{prev['subject']}', add={prev['add']}, avoid={prev['avoid']}\nUser: {text}"
            if refine else text)
    out = brain.ask_json(SYSTEM, user, WHAT_SCHEMA, EXAMPLES, max_tokens=80)
    if not out:
        return None
    subject = str(out.get("subject") or "")[:80]
    allowed = _words(text) | (_words(prev["subject"] + " " + " ".join(prev["add"])) if refine else set())
    if not subject or not (_words(subject) & allowed):
        return None                                  # it named something nobody asked for
    said = _stems(text + " " + " ".join(plan["avoid"]))
    avoid = plan["avoid"] + [str(a)[:40] for a in out.get("avoid") or [] if _stems(str(a)) & said]
    add = [_mood(str(a).lower()[:40]) for a in out.get("add") or [] if str(a).strip() and not _FORMATISH.search(str(a))]
    if refine:
        add = list(dict.fromkeys(prev["add"] + add))
    return {"subject": subject, "add": list(dict.fromkeys(add))[:6], "avoid": _dedupe_stems(avoid)[:6]}


_FORMATISH = re.compile(r"^\s*\d+\s*(of them)?\s*$|\b(new|newest|latest|recent|this (week|month|year)|today|wallpapers?|4k|1080p|1440p|hd|"
                        r"phone|desktop|pfp|avatar|high res\w*|quality|popular|trending)\b", re.I)


def _stems(x: str) -> set[str]:
    return {re.sub(r"(es|s)$", "", w) for w in _words(x)}


def _dedupe_stems(items: list[str]) -> list[str]:
    out, seen = [], set()
    for a in items:
        k = frozenset(_stems(a))
        if k and k not in seen:
            seen.add(k)
            out.append(a)
    return out


def understand(text: str, prev: dict | None) -> tuple[dict, str]:
    """(plan, how): 'model' when the local model helped, else 'rules'."""
    plan = plan_rules(text, prev)
    if plan["intent"] in ("new", "refine") and brain.ready():
        what = what_model(text, plan, prev)
        if what:
            plan.update(what)
            return plan, "model"
    return plan, "rules"


# ------------------------------------------------------------------ checking results

def _people(tags: set[str]) -> int | None:
    """How many people the tags say are in the picture (Danbooru '2girls', Zerochan 'three_girls',
    'trio'), or None if they don't say."""
    n, seen = 0, False
    for t in tags:
        m = re.fullmatch(r"(\d|one|two|three|four|five|six|seven|eight)\+?_?(girl|boy|other|male|female)s?", t)
        if m:
            k = m.group(1)
            n += int(k) if k.isdigit() else _NUM[k]
            seen = True
    if not seen:
        for t, k in _COUNT_WORDS.items():
            if t in tags:
                return k
    return n if seen else None


def check(post: dict, plan: dict, chars: set[str], level: int = 0) -> str | None:
    """None if the post fits the plan, else why not. level loosens: 1 = a step lower
    resolution (and close matches), 2 = also wider shape range, 3 = also other characters."""
    w, h = post.get("width") or 0, post.get("height") or 0
    if post.get("is_video"):
        return "video"
    if post.get("close") and level < 1:
        return "close match"
    spec = PURPOSES.get(plan["purpose"], {})
    res_steps = list(RES)
    res = plan["min_resolution"]
    if level >= 1 and res != "any":
        res = res_steps[max(1, res_steps.index(res) - 1)]
    need_w = max(spec.get("min_w", 0), RES[res] if plan["purpose"] != "phone wallpaper" else 0)
    need_h = max(spec.get("min_h", 0), RES[res] if plan["purpose"] == "phone wallpaper" else 0)
    if level >= 1:
        need_w, need_h = int(need_w * 0.8), int(need_h * 0.8)
    if w and (w < need_w or h < need_h):
        return "too small"
    if not w and (need_w or need_h):
        return "size unknown"
    ar = w / h if w and h else 0
    lo, hi = spec.get("ar", (0, 99))
    if level >= 2:
        lo, hi = lo * 0.85, hi * 1.2
    o = plan["orientation"]
    if ar and (not lo <= ar <= hi or (o == "landscape" and ar < 1.1) or (o == "portrait" and ar > 0.9)
               or (o == "square" and not 0.8 <= ar <= 1.25)):
        return "wrong shape"
    if plan["only_them"] and level < 3:
        tags = set(post.get("tags") or [])
        if tags & CROWD:
            return "crowd"
        named = set(post.get("characters") or [])
        if chars and named and named - chars:
            return "other characters"
        n = _people(tags)
        if n is not None and chars and n > len(chars):
            return "other characters"
        if chars and not named and n is None:
            return "can't confirm who's in it"           # only once nothing better is left
    return None


async def _learn_characters(client, posts: list[dict]) -> None:
    """Sites without tag categories (Gelbooru, Konachan, Yande.re, Zerochan...): find which of a
    post's tags are characters, from the app's Danbooru tag dictionary (cached on disk)."""
    from .. import tags as tagmod
    todo = [p for p in posts if not p.get("characters") and p.get("tags") and "_learned" not in p]
    names = list(dict.fromkeys(t for p in todo for t in (p.get("tags") or [])[:60]))[:500]
    if not names:
        return
    try:
        info = await tagmod.lookup(client, names)
    except Exception:  # noqa: BLE001 - no dictionary: the check stays cautious instead
        return
    for p in todo:
        p["characters"] = [t for t in p["tags"] if (info.get(t) or {}).get("category") == "character"]
        p["_learned"] = True


# ------------------------------------------------------------------ the conversation

class Conversation:
    def __init__(self):
        self.id = uuid.uuid4().hex[:12]
        self.plan: dict | None = None
        self.tags: list[str] = []
        self.exclude: list[str] = []
        self.chars: set[str] = set()
        self.search_id: str | None = None
        self.pool: list[dict] = []
        self.shown: set[str] = set()
        self.last_picks: list[dict] = []
        self.step = ""
        self.used = time.time()


_convs: dict[str, Conversation] = {}


def conversation(cid: str | None) -> Conversation:
    c = _convs.get(cid or "")
    if not c:
        c = Conversation()
        if cid and re.fullmatch(r"[A-Za-z0-9_-]{6,40}", cid):
            c.id = cid                          # the page picks the id, so it can show progress at once
        _convs[c.id] = c
        if len(_convs) > 20:
            del _convs[min(_convs, key=lambda k: _convs[k].used)]
    c.used = time.time()
    return c


def _key(p: dict) -> str:
    return f"{p.get('source')}:{p.get('id')}"


async def handle(client, cid: str | None, message: str, nsfw: bool, no_ai: bool, sources: list[str] | None) -> dict:
    from .. import server, tags as tagmod
    conv = conversation(cid)
    text = message.strip()[:600]
    try:
        safety.check_query(text, nsfw)
    except safety.Blocked as e:
        return {"conv": conv.id, "reply": str(e), "results": []}
    conv.step = "Reading your request…"
    plan, how = await asyncio.to_thread(understand, text, conv.plan)
    prev = conv.plan
    notes: list[str] = []
    if plan["intent"] == "similar":
        picks = conv.last_picks
        i = plan["pick"]
        if not picks or not (1 <= i <= len(picks) or i == -1):
            return {"conv": conv.id, "reply": f"I don't have a result #{plan['pick']} to compare with.", "results": [],
                    "plan": plan, "how": how}
        ref = picks[i - 1] if i > 0 else picks[-1]
        conv.shown = {_key(ref)}                    # never offer the picture itself back
        conv.step = "Looking at that picture's tags…"
        sim = await server._similar_tags(ref, conv.tags)
        new_tags = [t["name"] for t in sim]
        plan = {**(prev or default_plan()), "intent": "similar", "pick": i}
        notes.append(f"Searching for pictures like #{i if i > 0 else len(picks)}: {', '.join(new_tags)}")
        await _start(conv, client, new_tags, conv.exclude, plan, nsfw, no_ai, sources)
    elif plan["intent"] == "more" and conv.search_id:
        plan = {**prev, "intent": "more"}
    else:
        want = " ".join(x for x in [plan["subject"], *plan["add"]] if x) + "".join(f", without {a}" for a in plan["avoid"])
        if not want.strip():
            return {"conv": conv.id, "reply": "What should I look for? A character, series, artist or a scene.",
                    "results": [], "plan": plan, "how": how}
        conv.step = "Matching your words to tags…"
        it = await tagmod.interpret(client, want, nsfw=nsfw)
        tag_list = [t["name"] for t in it["tags"]]
        excl = [t["name"] for t in it.get("exclude", [])]
        if not tag_list:
            miss = ", ".join(it.get("unmatched") or [want])
            return {"conv": conv.id, "reply": f"I couldn't match “{miss}” to anything on the boards. Try a character, "
                    "series or artist name (any word order is fine).", "results": [], "plan": plan, "how": how}
        if it.get("unmatched"):
            notes.append("Not matched (left out): " + ", ".join(it["unmatched"]))
        conv.chars = {t["name"] for t in it["tags"] if t.get("category") == "character"}
        try:
            await _start(conv, client, tag_list, excl, plan, nsfw, no_ai, sources)
        except Exception as e:  # noqa: BLE001 - e.g. a refused search
            return {"conv": conv.id, "reply": getattr(e, "detail", None) or str(e), "results": [], "plan": plan, "how": how}
    conv.plan = plan
    picks, relaxed, looked = await _collect(conv, client, plan)
    conv.last_picks = picks
    for p in picks:
        conv.shown.add(_key(p))
    return {"conv": conv.id, "plan": plan, "how": how, "tags": conv.tags, "exclude": conv.exclude,
            "results": picks, "reply": _reply(plan, picks, relaxed, looked, notes, conv),
            "search": {"tags": conv.tags, "exclude": conv.exclude, "mode": plan["sort"]}}


async def _start(conv, client, tag_list, excl, plan, nsfw, no_ai, sources):
    from .. import server
    conv.step = "Searching the sites…"
    conv.tags, conv.exclude, conv.pool = tag_list, excl, []
    body = server.SearchIn(tags=tag_list, exclude=excl, nsfw=nsfw, no_ai=no_ai, mode=plan["sort"], media="images",
                           sources=sources or None)
    res = await server.run_search(body)
    conv.search_id = res["id"]
    conv.pool.extend(res["results"])


async def _collect(conv, client, plan, budget: float = 30.0):
    """Keep fetching until enough results fit the plan (or the time budget is used)."""
    from .. import search
    want = plan["count"]
    t0 = time.monotonic()
    looked = 0

    def fits(level):
        out, artists = [], {}
        for p in conv.pool:
            if _key(p) in conv.shown and plan["intent"] in ("more", "similar"):
                continue
            if check(p, plan, conv.chars, level):
                continue
            a = (p.get("artists") or [""])[0]
            if a and artists.get(a, 0) >= 2:           # variety: two per artist at most
                continue
            artists[a] = artists.get(a, 0) + 1
            out.append(p)
        return out

    sess = search.get(conv.search_id) if conv.search_id else None
    batches = 0
    if plan["only_them"]:
        await _learn_characters(client, conv.pool)
    while sess and len(fits(0)) < want and batches < 12 and time.monotonic() - t0 < budget:
        conv.step = f"Checked {len(conv.pool)} results, {len(fits(0))} fit so far…"
        res = await search.next_batch(client, sess)
        batches += 1
        if plan["only_them"]:
            await _learn_characters(client, res["results"])
        conv.pool.extend(res["results"])
        if res.get("done"):
            break
    looked = len(conv.pool)
    picks = fits(0)[:want]
    relaxed = []
    for level, why in ((1, "a bit smaller or a close match"), (2, "a slightly different shape"),
                       (3, "maybe with other characters")):
        if len(picks) >= want:
            break
        if level == 3 and not plan["only_them"]:
            continue
        have = {_key(p) for p in picks}
        extra = [p for p in fits(level) if _key(p) not in have][:want - len(picks)]
        if extra:
            relaxed.append((why, len(extra)))
            for p in extra:
                p = dict(p, agent_note=why)
                picks.append(p)
    return picks, relaxed, looked


def _reply(plan, picks, relaxed, looked, notes, conv) -> str:
    what = " + ".join(t.replace("_", " ") for t in conv.tags)
    bits = []
    if plan["purpose"] != "any":
        bits.append(plan["purpose"])
    if plan["min_resolution"] != "any":
        bits.append(f"at least {plan['min_resolution']}")
    if plan["only_them"] and conv.chars:
        bits.append("only them in the picture")
    if conv.exclude:
        bits.append("without " + ", ".join(e.replace("_", " ") for e in conv.exclude))
    if plan["sort"] != "best":
        bits.append(plan["sort"])
    head = f"Searched for {what}" + (f" ({'; '.join(bits)})" if bits else "") + "."
    if not picks:
        msg = f"{head} I checked {looked} results and none fit."
        if plan["min_resolution"] != "any" or plan["purpose"] != "any":
            msg += " Try a lower resolution or a different shape."
        return " ".join([msg] + notes)
    msg = f"{head} Checked {looked} results; here are the best {len(picks)}."
    if relaxed:
        msg += " Not enough fit exactly, so I added " + " and ".join(f"{n} {why}" for why, n in relaxed) + "."
    msg += " Say “more”, “darker”, “phone version”, or “more like #2”."
    return " ".join([msg] + notes)
