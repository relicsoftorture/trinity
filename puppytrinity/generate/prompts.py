"""Prompt building. Tag-style for Animagine; the character comes from the verified tag only.

Nothing here describes a character's appearance, age or personality: that would be invention.
The prompt order and quality/negative tags follow the Animagine XL 4.0 model card
(count, character, series, rating, details, quality tags).
"""
from __future__ import annotations

import re

from .. import characters

QUALITY_TAGS = "masterpiece, high score, great score, absurdres"
DEFAULT_NEGATIVE = ("lowres, bad anatomy, bad hands, text, error, missing finger, extra digits, fewer digits, cropped, "
                    "worst quality, low quality, low score, bad score, average score, signature, watermark, username, blurry")
COUNTS = re.compile(r"(?<![a-z])(\d+)(girls?|boys?|others?)(?![a-z])", re.IGNORECASE)


def spaced(tag: str) -> str:
    return tag.replace("_", " ").strip()


def build_tags(prompt: str, preset: str | None = None, quality: bool = True) -> str:
    """Put the character first (after a count tag if the user wrote one), keep the user's words,
    add the model's quality tags at the end. Idempotent: tags already present aren't repeated."""
    parts = [p.strip() for p in prompt.replace("\n", ", ").split(",") if p.strip()]
    lower = [p.lower() for p in parts]
    pr = characters.get(preset) if preset else None
    if pr:
        name = spaced(pr.tag)
        if name.lower() not in lower:
            at = 0
            while at < len(parts) and COUNTS.fullmatch(parts[at]):
                at += 1
            parts.insert(at, name)
    if quality:
        have = {p.lower() for p in parts}
        for q in (t.strip() for t in QUALITY_TAGS.split(",")):
            if q not in have:
                parts.append(q)
    return ", ".join(parts)


def build_natural(prompt: str, preset: str | None = None) -> str:
    """For hosted language models: the user's text, naming the preset character, no invented traits."""
    pr = characters.get(preset) if preset else None
    if pr and pr.label.lower() not in prompt.lower():
        return f"{prompt.strip()} (character: {pr.label})"
    return prompt.strip()


def negative(user: str, quality: bool = True) -> str:
    user = (user or "").strip()
    if not quality:
        return user
    return f"{user}, {DEFAULT_NEGATIVE}" if user else DEFAULT_NEGATIVE
