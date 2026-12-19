"""Character presets: a character Trinity treats as a first-class search target.

The preset knows only what the tag database already says: the canonical tag, the words a person
types for it, and how strongly to prefer exact matches when ranking. It carries no appearance,
age, personality or lore: nothing here is invented. For image generation the character's look
comes from the tag and from reference pictures YOU select (generate.py), never from this file.

Presets are a default target, not a restriction: they only act when the search names the
character, and every other search behaves exactly as before.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    tag: str                                       # canonical Danbooru tag (verified against the tag list at use)
    phrases: tuple[tuple[str, ...], ...]           # token runs that always mean this character
    bare: tuple[str, ...] = ()                     # a lone name that means her unless the text says otherwise
    exact_weight: float = 1.0                      # ranking: how much the exact character matters
    note: str = ""
    adult_verified: bool = False                   # True only if an official source states she is an adult


MIMI = Preset(
    key="mimi", label="Mimi (Typh)", tag="mimi_(typh)",
    phrases=(("mimi", "typh"), ("typh", "mimi"), ("mimi", "(typh)")),
    bare=("mimi",),
    exact_weight=1.6,
    note="Canonical Danbooru tag mimi_(typh). The tag, not a description, defines who she is.")

PRESETS: dict[str, Preset] = {MIMI.key: MIMI}
DEFAULT_KEY = "mimi"
_BY_TAG = {p.tag: p for p in PRESETS.values()}


def get(key: str) -> Preset | None:
    return PRESETS.get(key)


def for_tag(tag: str) -> Preset | None:
    return _BY_TAG.get(tag)


def for_query(query_tags) -> Preset | None:
    """The preset a search is about: its canonical tag is one of the requested tags."""
    for t in query_tags:
        p = _BY_TAG.get(t)
        if p:
            return p
    return None


def _norm(tok: str) -> str:
    t = tok.lower().strip().strip("_")
    return re.sub(r"^\(|\)$", "", t) if t.startswith("(") and t.endswith(")") else t.replace("(", "").replace(")", "")


def collapse(seg_tokens: list[list[str]], bare: bool = True) -> tuple[list[list[str]], list[dict]]:
    """Replace each run of typed words that names a preset character by that character's
    canonical tag (one token), so the normal resolver verifies it against the tag list.

    "mimi (typh)", "mimi typh", "mimi_(typh)" always match. A lone "mimi" matches only when
    `bare` is on and the next word doesn't point somewhere else: "mimi (princess connect)" and
    "mimi from <series>" are left to the normal resolver. Nothing else is touched ("nekomimi"
    is a different word; "typh" alone is the artist, not the character)."""
    hits: list[dict] = []
    out: list[list[str]] = []
    for toks in seg_tokens:
        low = [_norm(t) for t in toks]
        new, i = [], 0
        while i < len(toks):
            matched = None
            for p in PRESETS.values():
                for run in p.phrases:
                    n = len(run)
                    if tuple(low[i:i + n]) == tuple(_norm(r) for r in run):
                        matched = (p, n, "full")
                        break
                if matched:
                    break
            if not matched:
                for p in PRESETS.values():
                    if bare and low[i] in p.bare:
                        nxt = toks[i + 1] if i + 1 < len(toks) else ""
                        points_elsewhere = nxt.startswith("(") or nxt.lower() in ("from", "of")
                        if not points_elsewhere:
                            matched = (p, 1, "bare")
                            break
            if matched:
                p, n, kind = matched
                hits.append({"preset": p.key, "tag": p.tag, "kind": kind, "from": " ".join(toks[i:i + n])})
                new.append(p.tag)
                i += n
            else:
                new.append(toks[i])
                i += 1
        out.append(new)
    return out, hits


def other_same_name(preset: Preset, tag: str) -> bool:
    """A different character that shares the preset's first name (mimi_(other_series), mimi_...).
    Structural, so it needs no list of real tags: used to keep these from standing in for her."""
    if tag == preset.tag:
        return False
    base = re.split(r"_\(", tag)[0]
    return base in preset.bare


def exact_hit(post_tags, post_characters, preset: Preset) -> bool:
    return preset.tag in post_tags or preset.tag in (post_characters or ())


def conflicts(post_tags, post_characters, preset: Preset) -> bool:
    """The post names a *different* same-name character and not this one."""
    if exact_hit(post_tags, post_characters, preset):
        return False
    return any(other_same_name(preset, t) for t in set(post_tags) | set(post_characters or ()))


def public() -> list[dict]:
    return [{"key": p.key, "label": p.label, "tag": p.tag, "note": p.note, "default": p.key == DEFAULT_KEY}
            for p in PRESETS.values()]
