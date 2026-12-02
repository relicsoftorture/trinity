"""Words -> GIF settings. "snow at night with her hair blowing", then feedback like "hair moves
more", "slower", "no zoom", "less obvious". Plain-word rules always work; when the local agent
model is installed it reads the text first and the rules are the fallback."""
from __future__ import annotations

import copy
import re

from . import engine

_W = {
    "fireflies": r"fire ?fl(y|ies)|lightning bugs?|glow ?bugs?",
    "flicker": r"flicker\w*|candle\w*|(?<!\w)fire(?! ?fl)(light)?\b|torch\w*|lantern\w*|campfire",
    "parallax": r"parallax|depth|3d|2\.5d|dimension\w*|pop out|orbit",
    "breathing": r"breath\w*|alive|idle|living",
    "sway": r"hair|sway\w*|wind\w*|breez\w*|blow\w*|flutter\w*|cloth\w*|dress|skirt|cape|ribbon\w*|scarf|flag|cloak",
    "ripple": r"water|ripple\w*|waves?|reflection\w*|lake|river|sea|ocean|pond|puddle\w*",
    "zoom": r"zoom\w*|push(ing)? in|dolly|closer",
    "pan": r"pan(ning)?|drift\w*|camera mov\w*|slid\w*",
    "snow": r"snow\w*|winter\w*|blizzard|frost\w*",
    "rain": r"rain\w*|storm\w*|drizzl\w*|downpour",
    "petals": r"petals?|sakura|cherry ?blossoms?|blossoms?|flowers? falling|falling flowers?",
    "leaves": r"lea(f|ves)|autumn|foliage",
    "sparkles": r"sparkl\w*|glitter\w*|twinkl\w*|shin(e|y|ing)|stars?|magic(al)?|glint\w*",
    "dust": r"dust\w*|motes?|particles?|bokeh|floating lights?|specks?",
    "glow": r"glow\w*|bloom|radian\w*|luminous|light pulse|shimmer\w*",
}
_TINT = {"night": r"night\w*|moon\w*|midnight|dark(ness)?", "sunset": r"sunset|golden hour|dusk|evening|sunrise|dawn",
         "warm": r"warm\w*|cozy|cosy", "cool": r"cold|cool|icy|chilly", "dream": r"dream\w*|ethereal|soft focus|hazy"}
_NEG = r"(no|not|without|remove|stop|drop|turn off|get rid of|less of the|kill|disable|don'?t (want|need)|lose)"
_MORE = r"(much |way |a lot |lots )?(more|stronger|bigger|heavier|intense|increase|exaggerat\w*|lots of|a lot of|plenty of|heavy|harder|wilder|crank)"
_LESS = r"(less|subtle\w*|lighter|gentl\w*|softer|weaker|smaller|reduce|tone( it)? down|calm\w*|a bit|slightly|tiny|barely|minimal)"
_FAST = r"(faster|quicker|speed (it )?up|more quickly|rapid|hurry)"
_SLOW = r"(slower|slow (it )?down|more slowly|lazier|relaxed|leisurely|calmer)"
_GLOBAL_LESS = r"(less obvious|more subtle|too much|over the top|overdone|too strong|too intense|tone (it|everything) down)"
_GLOBAL_MORE = r"(more dramatic|more noticeable|more movement|more motion|more alive|too subtle|can'?t see|barely moves|more obvious)"
_SIZE_UP = r"(bigger|larger)"
_SIZE_DOWN = r"(smaller|tinier)"


def _find(pattern: str, text: str):
    return re.search(rf"(?<![a-z]){pattern}(?![a-z])", text)


def _effects_in(text: str) -> list[str]:
    found = [k for k, pat in _W.items() if _find(pat, text)]
    if "fireflies" in found and "flicker" in found and not re.search(r"(?<![a-z])(candle|torch|lantern|campfire|firelight)", text):
        found.remove("flicker")
    if any(_find(p, text) for p in _TINT.values()):
        found.append("tint")
    return found


def _pos(k: str, text: str) -> int:
    pats = list(_TINT.values()) if k == "tint" else [_W[k]]
    hits = [m.start() for m in (_find(pat, text) for pat in pats) if m]
    return min(hits) if hits else len(text)


def _tint_mode(text: str) -> str | None:
    for mode, pat in _TINT.items():
        if _find(pat, text):
            return mode
    return None


def apply_text(params: dict, text: str, first: bool = False) -> tuple[dict, list[str]]:
    """Return (new params, what changed in words). first=True: a description of a new GIF."""
    p = copy.deepcopy(engine.clean_params(params))
    eff = p["effects"]
    notes: list[str] = []
    t = " " + text.lower().replace("’", "'") + " "
    m = re.search(r"(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds?)\b", t)
    if m:
        p["duration"] = float(m.group(1))
        notes.append(f"Loop length: {p['duration']:g} s")
    elif _find(r"longer", t):
        p["duration"] += 2
        notes.append(f"Loop length: {p['duration']:g} s")
    elif _find(r"shorter", t):
        p["duration"] = max(1.5, p["duration"] - 1.5)
        notes.append(f"Loop length: {p['duration']:g} s")
    if _find(_GLOBAL_LESS, t):
        for k, e in eff.items():
            if e["on"] and k != "tint":
                e["amount"] *= 0.65
        notes.append("Everything toned down")
    elif _find(_GLOBAL_MORE, t):
        for k, e in eff.items():
            if e["on"] and k != "tint":
                e["amount"] *= 1.4
        notes.append("Everything stronger")
    last: list[str] = []
    for clause in re.split(r"[,.;!?]| and | but | also | plus | then ", t):
        c = " " + clause.strip() + " "
        names = _effects_in(c)
        neg = _find(_NEG, c)
        more, less = _find(_MORE, c), _find(_LESS, c)
        fast, slow = _find(_FAST, c), _find(_SLOW, c)
        if not names and last and (more or less or fast or slow) and not neg:
            names = last                               # "petals bigger and faster": still the petals
        if names:
            last = names
        if not names:
            if (fast or slow) and not first:          # "slower" on its own: the whole loop
                p["duration"] = min(10.0, p["duration"] * 1.4) if slow else max(1.5, p["duration"] / 1.4)
                notes.append(f"Everything {'slower' if slow else 'faster'} (loop {p['duration']:.1f} s)")
            continue
        for k in names:
            e = eff[k]
            label = engine.EFFECTS[k]["label"]
            if neg and neg.start() < _pos(k, c):          # "no zoom", "without the snow"
                if e["on"]:
                    e["on"] = False
                    notes.append(f"{label}: off")
                continue
            if k == "tint":
                mode = _tint_mode(c) or e.get("mode", "night")
                if not e["on"] or mode != e.get("mode"):
                    e["on"], e["mode"] = True, mode
                    notes.append(f"Colour mood: {mode}")
            elif not e["on"]:
                e["on"] = True
                notes.append(f"{label}: on")
            if more:
                f = 2.0 if re.search(r"(much|way|a lot) more", c) else 1.5
                if k in engine.PARTICLES and _find(_SIZE_UP, c) and not _find(r"more", c):
                    e["size"] = min(2.5, e.get("size", 1.0) * 1.35)
                    notes.append(f"{label}: bigger")
                else:
                    e["amount"] *= f
                    notes.append(f"{label}: stronger (x{f:g})")
            elif less:
                if k in engine.PARTICLES and _find(_SIZE_DOWN, c):
                    e["size"] = max(0.5, e.get("size", 1.0) / 1.35)
                    notes.append(f"{label}: smaller")
                else:
                    e["amount"] *= 0.6
                    notes.append(f"{label}: subtler (x0.6)")
            if fast:
                e["speed"] *= 1.4
                notes.append(f"{label}: faster")
            elif slow:
                e["speed"] /= 1.4
                notes.append(f"{label}: slower")
    if first and not any(eff[k]["on"] for k in ("parallax", "breathing", "sway", "ripple", "zoom", "pan")):
        eff["parallax"]["on"] = eff["breathing"]["on"] = True
    return engine.clean_params(p), notes


# ------------------------------------------------------------------ with the local model

_SCHEMA = {
    "type": "object",
    "properties": {
        "changes": {"type": "array", "maxItems": 8, "items": {
            "type": "object",
            "properties": {
                "effect": {"type": "string", "enum": list(engine.EFFECTS)},
                "on": {"type": "boolean"},
                "strength": {"type": "string", "enum": ["same", "much weaker", "weaker", "stronger", "much stronger"]},
                "speed": {"type": "string", "enum": ["same", "slower", "faster"]},
                "mode": {"type": "string", "enum": ["none"] + engine.EFFECTS["tint"]["modes"]},
            },
            "required": ["effect", "on", "strength", "speed", "mode"], "additionalProperties": False}},
        "loop_seconds": {"type": "number"},
    },
    "required": ["changes", "loop_seconds"], "additionalProperties": False,
}
_SYSTEM = (
    "You set up a hand-animated loop for a still anime picture. You can only use these effects "
    "(nothing is redrawn): " + "; ".join(f"{k} = {v['label'].lower()}" for k, v in engine.EFFECTS.items()) +
    ". 'sway' and 'ripple' move an area the user paints. Read the user's words and list only the effects "
    "they ask to add, remove or change. Keep loop_seconds as given unless they ask for a longer/shorter/slower loop.")
_FACTORS = {"same": 1.0, "much weaker": 0.4, "weaker": 0.65, "stronger": 1.5, "much stronger": 2.2}


def apply_with_model(params: dict, text: str, ask, first: bool = False) -> tuple[dict, list[str]] | None:
    """ask(system, user, schema) -> dict or None. Returns None if the model can't help."""
    cur = engine.clean_params(params)
    on = [k for k, e in cur["effects"].items() if e["on"]]
    user = f"Effects now on: {', '.join(on) or 'none'}. Loop: {cur['duration']:g} s.\nUser: {text}"
    res = ask(_SYSTEM, user, _SCHEMA)
    if not isinstance(res, dict) or not res.get("changes"):
        return None
    p = copy.deepcopy(cur)
    notes = []
    for ch in res["changes"]:
        k = ch.get("effect")
        if k not in p["effects"]:
            continue
        e, label = p["effects"][k], engine.EFFECTS[k]["label"]
        if not ch.get("on", True):
            if e["on"]:
                e["on"] = False
                notes.append(f"{label}: off")
            continue
        if not e["on"]:
            e["on"] = True
            notes.append(f"{label}: on")
        f = _FACTORS.get(ch.get("strength", "same"), 1.0)
        if f != 1.0:
            e["amount"] *= f
            notes.append(f"{label}: {'stronger' if f > 1 else 'subtler'} (x{f:g})")
        if ch.get("speed") in ("slower", "faster"):
            e["speed"] *= 1.4 if ch["speed"] == "faster" else 1 / 1.4
            notes.append(f"{label}: {ch['speed']}")
        if k == "tint" and ch.get("mode") in engine.EFFECTS["tint"]["modes"]:
            e["mode"] = ch["mode"]
    try:
        secs = float(res.get("loop_seconds") or cur["duration"])
        if abs(secs - cur["duration"]) > 0.2:
            p["duration"] = secs
            notes.append(f"Loop length: {min(10.0, max(1.5, secs)):g} s")
    except (TypeError, ValueError):
        pass
    if first and not any(p["effects"][k]["on"] for k in ("parallax", "breathing", "sway", "ripple", "zoom", "pan")):
        p["effects"]["parallax"]["on"] = p["effects"]["breathing"]["on"] = True
    return engine.clean_params(p), notes
