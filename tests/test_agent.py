"""The search agent: understanding requests and checking results."""
import asyncio

from puppytrinity.agent import brain, core


# ------------------------------------------------------------------ agent: understanding

def _plans(*msgs):
    prev, out = None, []
    for m in msgs:
        prev = core.plan_rules(m, prev)
        out.append(prev)
    return out


def test_agent_reads_format_and_exclusions():
    p = core.plan_rules("find me a rem and ram wallpaper for my 1440p monitor, no swimsuits", None)
    assert p["intent"] == "new" and p["subject"] == "rem and ram" and p["avoid"] == ["swimsuits"]
    assert p["purpose"] == "desktop wallpaper" and p["min_resolution"] == "1440p" and p["only_them"]
    p = core.plan_rules("show me 12 newest frieren pictures", None)
    assert p["subject"] == "frieren" and p["count"] == 12 and p["sort"] == "newest"
    assert core.plan_rules("honkai star rail kafka, only new stuff from this week", None)["sort"] == "newest"
    assert core.plan_rules("cute marin kitagawa pfp", None)["purpose"] == "avatar"


def test_agent_follow_ups():
    a, b, c, d, e = _plans("rem and ram 4k wallpaper", "darker", "could you get me that as a phone version",
                           "more like the second one", "more")
    assert b["intent"] == "refine" and b["add"] == ["dark"] and b["subject"] == "rem and ram"
    assert c["intent"] == "refine" and c["purpose"] == "phone wallpaper" and c["add"] == ["dark"]
    assert d["intent"] == "similar" and d["pick"] == 2
    assert e["intent"] == "more"


def test_agent_new_search_does_not_inherit_format():
    a, b = _plans("makima 4k wallpaper, newest", "cute marin kitagawa pfp")
    assert b["intent"] == "new" and b["min_resolution"] == "any" and b["sort"] == "best"
    a, b = _plans("makima 4k wallpaper", "now power")             # "now X": same format, new subject
    assert b["subject"] == "power" and b["min_resolution"] == "4k"


def test_agent_counts_are_not_result_numbers():
    a, b = _plans("cat girls", "show me cute cat girls, like 5 of them")
    assert b["intent"] == "new" and b["count"] == 5
    a, b = _plans("cat girls", "like #3")
    assert b["intent"] == "similar" and b["pick"] == 3
    a, b = _plans("cat girls", "the ones with glasses")
    assert b["intent"] == "refine" and "glasses" in b["add"]


def test_agent_model_cannot_override_plain_words(monkeypatch):
    monkeypatch.setattr(brain, "ready", lambda: True)
    # the model names something nobody asked for: ignored, the rules' reading is used
    monkeypatch.setattr(brain, "ask_json", lambda *a, **k: {"subject": "frieren", "add": [], "avoid": ["guns"]})
    p, how = core.understand("honkai star rail kafka wallpaper", None)
    assert how == "rules" and "kafka" in p["subject"]
    # a sensible answer is used, but it can't invent exclusions or drop the user's
    monkeypatch.setattr(brain, "ask_json", lambda *a, **k: {"subject": "rem and ram", "add": ["new this week", "5"],
                                                            "avoid": ["swimsuit", "guns"]})
    p, how = core.understand("rem and ram wallpaper, no swimsuits", None)
    assert how == "model" and p["avoid"] == ["swimsuits"] and p["add"] == [] and p["purpose"] == "desktop wallpaper"


# ------------------------------------------------------------------ agent: checking results

def _post(w, h, tags=(), chars=(), **kw):
    return {"source": "x", "id": "1", "width": w, "height": h, "tags": list(tags), "characters": list(chars), **kw}


def test_agent_checks_size_shape_and_who_is_in_it():
    plan = {**core.default_plan(), "purpose": "desktop wallpaper", "min_resolution": "1440p", "orientation": "landscape",
            "only_them": True}
    twins = {"rem_(re:zero)", "ram_(re:zero)"}
    assert core.check(_post(2560, 1440, ["2girls"], twins), plan, twins) is None
    assert core.check(_post(1920, 1080, ["2girls"], twins), plan, twins) == "too small"
    assert core.check(_post(1920, 1080, ["2girls"], twins), plan, twins, level=1) is None    # loosened
    assert core.check(_post(2560, 2560, [], twins), plan, twins) == "wrong shape"
    assert core.check(_post(2560, 1440, ["3girls"], twins | {"emilia_(re:zero)"}), plan, twins) == "other characters"
    assert core.check(_post(2560, 1440, ["three_girls", "trio"]), plan, twins) == "other characters"   # zerochan words
    assert core.check(_post(2560, 1440, ["group"]), plan, twins) == "crowd"
    assert core.check(_post(2560, 1440, ["blue_hair"]), plan, twins) == "can't confirm who's in it"
    assert core.check(_post(2560, 1440, ["blue_hair"]), plan, twins, level=3) is None
    assert core.check(_post(2560, 1440, close=True, chars=twins, tags=["2girls"]), plan, twins) == "close match"
    assert core.check(_post(2560, 1440, is_video=True), plan, twins) == "video"
    phone = {**core.default_plan(), "purpose": "phone wallpaper", "orientation": "portrait"}
    assert core.check(_post(1170, 2532), phone, set()) is None
    assert core.check(_post(3840, 2160), phone, set()) == "wrong shape"


def test_agent_refuses_blocked_requests():
    async def go():
        return await core.handle(None, None, "loli wallpaper", False, False, None)
    r = asyncio.run(go())
    assert r["results"] == [] and "minors" in r["reply"]
