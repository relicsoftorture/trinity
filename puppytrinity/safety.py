"""Content rules.

SFW mode: only posts rated general/safe are shown.
NSFW mode (needs 18+ confirmation): all ratings, BUT these are always excluded,
whatever the rating: content tagged as involving minors, and real people / photos.
Image boards tag these consistently, so filtering on tags is reliable.
"""
from __future__ import annotations

import re

# Post tags that are never shown in NSFW mode (and never shown with a non-general
# rating in any mode). Names as used by Danbooru/Gelbooru/e621/Rule34.
MINOR_TAGS = {
    "loli", "lolicon", "shota", "shotacon", "child", "children", "female_child", "male_child",
    "toddler", "baby", "infant", "young", "cub", "aged_down", "kindergarten_uniform",
    "elementary_school_student", "randoseru", "oppai_loli", "onee-loli", "onee-shota",
    "onii-shota", "lolidom", "child_on_child", "preteen", "underage",
    # Pixiv tags (Japanese)
    "ロリ", "ろり", "ロリコン", "ショタ", "しょた", "ショタコン", "幼女", "幼児", "子供", "こども", "児童",
    "小学生", "女子小学生", "男子小学生", "中学生", "女子中学生", "園児", "幼稚園児", "ペド", "赤ちゃん",
    "乳児", "js", "jc",
}
# The sexualised-minors categories themselves: refused as searches and never shown, in
# SFW mode too (a "general" rating doesn't make the category acceptable).
FETISH_MINOR_TAGS = {
    "loli", "lolicon", "shota", "shotacon", "oppai_loli", "onee-loli", "onee-shota", "onii-shota",
    "lolidom", "toddlercon", "child_on_child", "ロリ", "ろり", "ロリコン", "ショタ", "しょた", "ショタコン", "ペド",
}
_ALWAYS_BLOCK = re.compile(r"(?<![a-z])(loli(?!ta)\w*|shota\w*|toddlercon|pedo\w*|ロリ|ショタ|ペド)(?![a-z])", re.IGNORECASE)
REAL_TAGS = {"real_person", "photo_(medium)", "cosplay_photo", "irl", "photorealistic"}
AI_TAGS = {
    "ai生成", "aiイラスト", "ai-created",
    "ai-generated", "ai_generated", "ai-assisted", "ai_assisted", "ai_art", "ai-created",
    "stable_diffusion", "novelai", "nai_diffusion", "midjourney", "dall-e", "dalle",
    "ai_generated_background", "ai-generated_background", "ai_upscaled", "ai-upscaled",
}
AI_SOURCE_HOSTS = ("pixai.art", "civitai.com", "aibooru.online", "tensor.art", "seaart.ai",
                   "nijijourney", "midjourney.com", "novelai.net")

_QUERY_BLOCK = re.compile(
    r"(?<![a-z])(loli\w*|shota\w*|child(ren)?|kids?|toddlers?|bab(y|ies)|infants?|pre-?teens?|"
    r"under-?age|minors?|cub|young(er)?|little[ _](girl|boy)s?|aged[ _]down|elementary|"
    r"kindergarten|(1[0-7]|[1-9])[ _-]?(yo|years?[ _-]old)|real[ _]person|deep-?fake|celebrit(y|ies))(?![a-z])",
    re.IGNORECASE)


class Blocked(Exception):
    pass


def check_query(text: str, nsfw: bool) -> None:
    m = _ALWAYS_BLOCK.search(text.replace("_", " "))
    if m:
        raise Blocked(f"'{m.group(0)}' can't be searched: no sexualised content involving minors, "
                      "in any mode.")
    if not nsfw:
        return
    m = _QUERY_BLOCK.search(text.replace("_", " "))
    if m:
        raise Blocked(f"'{m.group(0)}' isn't allowed in NSFW mode: no content involving minors or "
                      "real people. Switch to SFW mode for non-sexual searches.")


def is_ai(tags: set[str], source_url: str = "") -> bool:
    if tags & AI_TAGS:
        return True
    s = (source_url or "").lower()
    return any(h in s for h in AI_SOURCE_HOSTS)


def allowed(tags: set[str], rating: str, nsfw: bool, extra_blacklist: set[str] = frozenset()) -> bool:
    """rating: g (general), s (sensitive), q (questionable), e (explicit)."""
    if tags & extra_blacklist:
        return False
    if tags & FETISH_MINOR_TAGS:
        return False
    if not nsfw:
        return rating == "g"
    if not tags:          # nothing to check it against: never shown in NSFW mode
        return False
    if tags & MINOR_TAGS or tags & REAL_TAGS:
        return False
    return True


def server_excludes(nsfw: bool) -> list[str]:
    """Exclusions to send to sources that allow many tags (fewer wasted results)."""
    return ["-loli", "-shota", "-young", "-cub", "-child"] if nsfw else ["-loli", "-shota"]
