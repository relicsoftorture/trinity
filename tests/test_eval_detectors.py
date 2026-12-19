"""The detector evaluators compute the right numbers (stub models, made-up data: no claim about the real models)."""
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import eval_detectors as E  # noqa: E402


def test_wilson_interval_and_auc():
    lo, hi = E.wilson(6, 40)
    assert lo < 0.15 < hi and 0.07 < lo and hi < 0.30
    assert E.wilson(0, 0) == (0.0, 1.0) and E.wilson(0, 200)[1] < 0.02
    assert E.auc([0.9, 0.8], [0.1, 0.2]) == 1.0 and E.auc([0.5], [0.5]) == 0.5 and E.auc([0.1], [0.9]) == 0.0


def test_noai_report_matches_hand_counts():
    rows = [("ai", "a", s) for s in (0.99, 0.9, 0.85, 0.6, 0.3)] + [("human", "x", s) for s in (0.05, 0.1, 0.85, 0.2)] + [("human", "y", 0.9)]
    r = E.analyse_noai(rows)
    t8 = next(t for t in r["thresholds"] if t["t"] == 0.8)
    assert t8["recall"] == pytest.approx(3 / 5) and t8["fpr"] == pytest.approx(2 / 5)
    assert r["fpr_by_group_at_0.8"] == {"x": 0.25, "y": 1.0}                 # one group can be worse than the average
    assert r["n_ai"] == 5 and r["n_human"] == 5 and 0.5 < r["auc"] < 1
    assert r["hide_mode_recommended"] is False and "NOT ENOUGH DATA" in r["verdict"]


def test_hide_mode_needs_many_human_pictures_in_many_groups_and_low_fpr():
    ai = [("ai", "m", 0.97)] * 60
    human = [("human", f"g{i % 12}", 0.02 + (i % 7) * 0.01) for i in range(240)]
    r = E.analyse_noai(ai + human)
    assert r["human_groups"] == 12 and r["hide_mode_recommended"] is True and r["recall_at_fpr_1pct"] == 1.0
    noisy = E.analyse_noai(ai + human + [("human", "g1", 0.99)] * 10)       # 10 confident false alarms
    assert noisy["hide_mode_recommended"] is False or noisy["recall_at_fpr_1pct"] < 1.0


def test_threshold_for_fpr():
    human = [i / 100 for i in range(100)]
    assert E.threshold_for_fpr(human, 0.05) == pytest.approx(0.95)


def test_similar_look_beats_random_when_groups_cluster_and_reports_confusions():
    vecs, grp = {}, {}
    for g, axis in (("a", 0), ("b", 1), ("c", 2)):
        for i in range(6):
            v = [0.0, 0.0, 0.0]
            v[axis] = 1.0
            v[(axis + 1) % 3] = 0.05 * i
            vecs[f"{g}{i}"], grp[f"{g}{i}"] = v, g
    r = E.analyse_look(vecs, grp)
    assert r["top1_same_group"] == 1.0 and r["map"] == 1.0 and r["random_top1"] < 0.5 and "NOT ENOUGH" in r["verdict"]
    grp["a0"] = "b"                                                             # a mislabelled/confusable picture shows up
    assert E.analyse_look(vecs, grp)["most_confused"]


def test_folder_runners_use_the_given_models(tmp_path):
    for lab, n in (("ai", 3), ("human", 4)):
        d = tmp_path / lab / "g1"
        d.mkdir(parents=True)
        for i in range(n):
            Image.new("RGB", (8, 8), (i * 40, 0, 0)).save(d / f"{i}.png")
    r = E.run_noai(tmp_path, scorer=lambda imgs: [0.9 if len(imgs[0]) % 2 == 0 else 0.1 for _ in imgs])
    assert r["n_ai"] + r["n_human"] == 7
    look = tmp_path / "look"
    for art in ("p", "q"):
        (look / art).mkdir(parents=True)
        for i in range(3):
            Image.new("RGB", (8, 8)).save(look / art / f"{i}.png")
    r2 = E.run_look(look, embedder=lambda items: {k: ([1.0, 0.0] if "/p/" in k else [0.0, 1.0]) for k, _ in items})
    assert r2["pictures"] == 6 and r2["top1_same_group"] == 1.0
