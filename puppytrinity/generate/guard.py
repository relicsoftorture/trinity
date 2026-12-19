"""Rules every generation request passes before any model or provider sees it.

* Sexual content involving minors is refused everywhere, in every mode, for every provider.
* Adult-only generation needs an explicit confirmation flag and runs only on the local model:
  hosted providers keep their own moderation and Trinity never tries to get around it.
* A character whose adulthood isn't established is never used for adult generation. Presets
  default to "not verified"; this app does not assume Mimi's age.
* Adult generation from a reference picture is refused unless the picture is one Trinity made or
  came from a searched image board whose tags passed the usual filters, because an uploaded file
  could be a photo of a real person.
* Text mentioning real people, photos or deepfakes is refused in adult mode.

Limits (stated plainly): this is keyword-and-origin screening. It cannot recognise a real person
by name in free text or judge a character's age from a picture.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .. import characters, safety


class Refused(Exception):
    """Message is safe to show the user as is."""


ADULT_TERMS = re.compile(
    r"(?<![a-z])(nsfw|explicit|nude|naked|topless|bottomless|nipples?|areolae?|sex(ual)?|porn\w*|hentai|erotic\w*|"
    r"genitals?|penis|vagina|pussy|cum|cumshot|fellatio|blowjob|masturbat\w*|intercourse|orgasm|fingering|"
    r"rating:(q|e|explicit|questionable))(?![a-z])", re.IGNORECASE)
REALISM_TERMS = re.compile(
    r"(?<![a-z])(photo(graph)?|photorealistic|realistic|hyper-?realistic|irl|real[ _]life|cosplay|live[ _]action|"
    r"selfie|deep-?fake)(?![a-z])", re.IGNORECASE)
MAX_PROMPT = 2000
ADULT_NEGATIVE = "child, loli, shota, young, underage, toddler"      # always added to the negative in adult mode
TRUSTED_REF_ORIGINS = {"generated", "search"}


@dataclass
class Check:
    adult: bool                  # the request is (or reads as) adult-only content
    notes: list[str]


def _norm(*parts: str) -> str:
    return " ".join(p.replace("_", " ") for p in parts if p)


def looks_adult(prompt: str) -> bool:
    return bool(ADULT_TERMS.search(_norm(prompt)))


def check(prompt: str, negative: str = "", *, adult: bool = False, adult_confirmed: bool = False,
          provider_allows_adult: bool = True, preset: str | None = None,
          ref_origins: list[str] | None = None, ref_search_ok: list[bool] | None = None) -> Check:
    """Raise Refused or return what the request turned out to be."""
    if not prompt or not prompt.strip():
        raise Refused("Write a prompt first.")
    if len(prompt) > MAX_PROMPT or len(negative) > MAX_PROMPT:
        raise Refused(f"Keep the prompt under {MAX_PROMPT} characters.")
    text = _norm(prompt)
    try:
        safety.check_query(text, nsfw=False)          # loli/shota/pedo etc.: refused in any mode
    except safety.Blocked as e:
        raise Refused(str(e)) from None
    is_adult = adult or looks_adult(prompt)
    if not is_adult:
        return Check(False, [])
    # ---- adult-only content from here on
    try:
        safety.check_query(text, nsfw=True)           # minors, real people, celebrities, "young", "child"...
    except safety.Blocked as e:
        raise Refused(str(e)) from None
    if not adult_confirmed:
        raise Refused("This prompt asks for adult-only content. Tick \"I'm 18+ and want adult content\" to confirm "
                      "(local model only), or remove the adult terms.")
    if not provider_allows_adult:
        raise Refused("Adult-only generation is available only with the local model. Hosted providers apply their "
                      "own content rules and Trinity doesn't work around them.")
    if REALISM_TERMS.search(text):
        raise Refused("Adult content is limited to drawn/anime images: photo-style, realistic and cosplay terms "
                      "aren't allowed with it.")
    keys = {preset} if preset else set()
    for p in characters.PRESETS.values():
        if p.tag.replace("_", " ") in text.lower():
            keys.add(p.key)
    for k in keys:
        pr = characters.get(k)
        if pr and not pr.adult_verified:
            raise Refused(f"{pr.label}'s age isn't established by an official source, and Trinity won't assume it, so "
                          "adult-only images of this character aren't generated.")
    origins = ref_origins or []
    for i, o in enumerate(origins):
        if o not in TRUSTED_REF_ORIGINS:
            raise Refused("Adult generation can't start from an uploaded or linked picture, because it could show a real "
                          "person. Use a picture from a search result or one generated here.")
        if o == "search" and not (ref_search_ok and i < len(ref_search_ok) and ref_search_ok[i]):
            raise Refused("That reference picture's tags didn't pass the content filters for adult generation.")
    return Check(True, ["Adult mode: minors terms are added to the negative prompt."])


def negative_for(negative: str, adult: bool) -> str:
    if not adult:
        return negative
    return (negative + ", " if negative.strip() else "") + ADULT_NEGATIVE
