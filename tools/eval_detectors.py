#!/usr/bin/env python3
"""Measure the two optional image models on YOUR labelled pictures.

    python tools/eval_detectors.py noai DIR     # Strict No-AI: DIR/ai/<group>/*.png and DIR/human/<group>/*.png
    python tools/eval_detectors.py look DIR     # Similar Look: DIR/<artist>/*.png  (one folder per artist or style)

Strict No-AI reports, per decision threshold: how many AI pictures are caught (recall) and how many human-drawn ones
are wrongly flagged (false-positive rate), each with a Wilson 95% interval, plus AUC, the threshold needed for a
1% / 5% false-positive rate, and the false-positive rate per <group> (e.g. per artist, style, or source), because an
average can hide one art style that always trips the detector. "hide" mode is only recommended when the human-drawn
false-positive rate is <= 1% on at least 200 human pictures from at least 10 groups; otherwise the report says no
and the app's default ("mark", or off) stays.

Similar Look reports, using the picture-embedding model: top-1 accuracy and recall@10 of "the nearest other picture is
by the same artist/style", mean average precision, and the same numbers for random ranking so you can see the lift;
and which artists get confused with which. Needs >= 8 groups of >= 6 pictures to say anything.

Nothing here is run by the app. Real anime pictures with trustworthy AI/human provenance are required; the tests use
stub models and tiny made-up data only.
"""
from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = {".png", ".jpg", ".jpeg", ".webp"}
MIN_HUMAN, MIN_GROUPS = 200, 10


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def auc(pos: list[float], neg: list[float]) -> float:
    """P(score of a random AI picture > score of a random human one); ties count half."""
    if not pos or not neg:
        return float("nan")
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def threshold_for_fpr(human: list[float], target: float) -> float:
    """Lowest threshold whose false-positive rate on the human pictures is <= target."""
    for t in sorted(set(human)):
        if sum(s >= t for s in human) / len(human) <= target:
            return t
    return min(1.0, max(human) + 1e-6)              # just above the highest-scoring human picture


def analyse_noai(rows: list[tuple[str, str, float]], thresholds=(0.5, 0.7, 0.8, 0.9, 0.95)) -> dict:
    """rows: (label 'ai'|'human', group, ai-probability)."""
    ai = [s for lab, _, s in rows if lab == "ai"]
    human = [s for lab, _, s in rows if lab == "human"]
    out = {"n_ai": len(ai), "n_human": len(human), "auc": round(auc(ai, human), 4) if ai and human else None, "thresholds": []}
    for t in thresholds:
        tp, fp = sum(s >= t for s in ai), sum(s >= t for s in human)
        out["thresholds"].append({"t": t, "recall": round(tp / len(ai), 3) if ai else None, "recall_ci": [round(x, 3) for x in wilson(tp, len(ai))],
                                  "fpr": round(fp / len(human), 3) if human else None, "fpr_ci": [round(x, 3) for x in wilson(fp, len(human))]})
    if human:
        out["threshold_for_fpr_1pct"] = threshold_for_fpr(human, 0.01)
        out["threshold_for_fpr_5pct"] = threshold_for_fpr(human, 0.05)
    groups = sorted({g for lab, g, _ in rows if lab == "human"})
    out["human_groups"] = len(groups)
    t0 = 0.8
    out["fpr_by_group_at_0.8"] = {g: round(sum(s >= t0 for lab, gg, s in rows if lab == "human" and gg == g)
                                           / max(1, sum(1 for lab, gg, _ in rows if lab == "human" and gg == g)), 3) for g in groups}
    best = max(out["thresholds"], key=lambda r: -1 if r["fpr"] is None else -r["fpr"] * 1000 + (r["recall"] or 0), default=None)
    ok = len(human) >= MIN_HUMAN and len(groups) >= MIN_GROUPS
    one = out.get("threshold_for_fpr_1pct")
    rec1 = (sum(s >= one for s in ai) / len(ai)) if ai and one is not None else 0.0
    out["recall_at_fpr_1pct"] = round(rec1, 3)
    out["hide_mode_recommended"] = bool(ok and rec1 >= 0.5 and one is not None and one < 1.0)
    out["verdict"] = ("Enough human-drawn pictures to judge." if ok else
                      f"NOT ENOUGH DATA to recommend 'hide' (need >= {MIN_HUMAN} human-drawn pictures from >= {MIN_GROUPS} groups; have {len(human)} from {len(groups)}).") + \
                     (" At a 1% false-positive rate it catches " + f"{rec1:.0%} of AI pictures." if human and ai else "")
    return out


def analyse_look(vectors: dict[str, list[float]], group_of: dict[str, str], k: int = 10, seed: int = 3) -> dict:
    """vectors: picture -> unit vector. How often are a picture's nearest neighbours by the same artist/style?"""
    keys = sorted(vectors)
    dot = lambda a, b: sum(x * y for x, y in zip(a, b))
    top1, rec, aps, conf = [], [], [], {}
    rng = random.Random(seed)
    base1, baserec = [], []
    for q in keys:
        g = group_of[q]
        same = [o for o in keys if o != q and group_of[o] == g]
        if not same:
            continue
        ranked = sorted((o for o in keys if o != q), key=lambda o: -dot(vectors[q], vectors[o]))
        top1.append(group_of[ranked[0]] == g)
        rec.append(sum(group_of[o] == g for o in ranked[:k]) / min(k, len(same)))
        hits, prec = 0, []
        for i, o in enumerate(ranked, 1):
            if group_of[o] == g:
                hits += 1
                prec.append(hits / i)
        aps.append(sum(prec) / len(same))
        if group_of[ranked[0]] != g:
            conf[(g, group_of[ranked[0]])] = conf.get((g, group_of[ranked[0]]), 0) + 1
        shuffled = [o for o in keys if o != q]
        rng.shuffle(shuffled)
        base1.append(group_of[shuffled[0]] == g)
        baserec.append(sum(group_of[o] == g for o in shuffled[:k]) / min(k, len(same)))
    groups = {}
    for g in set(group_of.values()):
        groups[g] = sum(1 for key in keys if group_of[key] == g)
    ok = len(groups) >= 8 and all(n >= 6 for n in groups.values())
    out = {"pictures": len(keys), "groups": len(groups), "top1_same_group": round(statistics.mean(top1), 3) if top1 else None,
           f"recall@{k}": round(statistics.mean(rec), 3) if rec else None, "map": round(statistics.mean(aps), 3) if aps else None,
           "random_top1": round(statistics.mean(base1), 3) if base1 else None, f"random_recall@{k}": round(statistics.mean(baserec), 3) if baserec else None,
           "most_confused": sorted(((f"{a} -> {b}", n) for (a, b), n in conf.items()), key=lambda x: -x[1])[:5],
           "verdict": "Enough groups to judge." if ok else "NOT ENOUGH DATA (need >= 8 artists/styles with >= 6 pictures each)."}
    return out


def _images(folder: Path):
    return sorted(p for p in folder.rglob("*") if p.suffix.lower() in EXT)


def run_noai(root: Path, scorer=None) -> dict:
    sys.path.insert(0, str(ROOT))
    if scorer is None:
        from puppytrinity import aidetect
        scorer = aidetect.score
    rows = []
    for lab in ("ai", "human"):
        for f in _images(root / lab):
            rel = f.relative_to(root / lab)
            group = rel.parts[0] if len(rel.parts) > 1 else "(none)"
            s = scorer([f.read_bytes()])[0]
            if s is not None:
                rows.append((lab, group, s))
    return analyse_noai(rows)


def run_look(root: Path, embedder=None) -> dict:
    sys.path.insert(0, str(ROOT))
    if embedder is None:
        from puppytrinity import visual
        embedder = visual.embed
    items, group_of = [], {}
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        for f in _images(d):
            items.append((str(f), f.read_bytes()))
            group_of[str(f)] = d.name
    vecs = {k: [float(x) for x in v] for k, v in embedder(items).items()}
    return analyse_look(vecs, {k: group_of[k] for k in vecs})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["noai", "look"])
    ap.add_argument("dir")
    a = ap.parse_args(argv)
    import json
    res = run_noai(Path(a.dir)) if a.what == "noai" else run_look(Path(a.dir))
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
