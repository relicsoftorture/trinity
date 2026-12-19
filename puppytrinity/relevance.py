"""How well a post matches what was asked for: tag coverage, character relevance, query relevance.

Pure functions over a post's metadata (its tags, characters, series). Metadata is the first and
strongest signal; the optional image-text model (semantic.py) only adds to it.
"""
from __future__ import annotations

import re

from . import characters

# how much a missing tag costs, by what kind of tag it is
CATEGORY_WEIGHT = {"character": 2.0, "artist": 1.6, "copyright": 1.2, "general": 1.0, "meta": 0.5}
_WORD = re.compile(r"[a-z0-9]+")


def has(tags: set[str], t: str, expand: dict) -> bool:
    """Post has tag t, or a more specific tag that implies it (cup <- mug, teacup)."""
    return t in tags or bool(tags & expand.get(t, set()))


def _partial(tags: set[str], t: str) -> bool:
    """Wanted holding_cup, the post has cup: half a match, never a full one."""
    words = {w for w in re.sub(r"[()]", "", t).split("_") if len(w) > 2}
    return any(w in tags for w in words)


def coverage(post_tags: set[str], wanted: list[str], expand: dict, cats: dict) -> tuple[float, float, list[str]]:
    """(plain fraction present, category-weighted fraction present, missing tags)."""
    if not wanted:
        return 1.0, 1.0, []
    got = tot = wgot = wtot = 0.0
    missing = []
    for t in wanted:
        w = CATEGORY_WEIGHT.get(cats.get(t, "general"), 1.0)
        tot += 1
        wtot += w
        if has(post_tags, t, expand):
            got += 1
            wgot += w
        elif _partial(post_tags, t):
            got += 0.5
            wgot += 0.5 * w
            missing.append(t)
        else:
            missing.append(t)
    return got / tot, wgot / wtot, missing


def _base(tag: str) -> str:
    return re.split(r"_\(", tag)[0]


def same_name_conflict(wanted_char: str, post_chars: set[str]) -> bool:
    """The post names another character with the same first name (rem_(re:zero) wanted, rem_(death_note)
    shown) and not the wanted one. Works for any character, no list of tags needed."""
    if wanted_char in post_chars:
        return False
    b = _base(wanted_char)
    return any(c != wanted_char and _base(c) == b for c in post_chars)


def character_relevance(tags: set[str], post_chars: list[str], wanted: list[str], focus: float,
                        preset=None) -> float | None:
    """0..1: does it show exactly the searched character(s)? None when no character was searched."""
    if not wanted:
        return None
    pc = set(post_chars) | {t for t in tags if t in wanted}
    got = 0.0
    for c in wanted:
        if c in pc:
            got += 1.0
        elif same_name_conflict(c, pc | tags):
            got += 0.0
        elif _partial(tags, c) and not post_chars:
            got += 0.35                        # site without tag categories: first-name word only
    r = got / len(wanted)
    if preset is not None and characters.conflicts(tags, pc, preset):
        r *= 0.2
    return r * focus


def query_relevance(weighted_cov: float, semantic: float | None, conflict: bool) -> float:
    """Category-weighted tag match, lifted a little (never replaced) by the image-text model."""
    r = weighted_cov
    if semantic is not None:
        r = 0.8 * r + 0.2 * semantic if r > 0 else max(r, 0.5 * semantic)
    return r * (0.5 if conflict else 1.0)
