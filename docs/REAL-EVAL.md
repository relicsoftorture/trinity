# Evaluating ranking on real results

`docs/ranking-benchmark.txt` comes from a **synthetic** dataset (`tests/make_rank_eval.py`): useful for catching
regressions and for ablations, but it cannot tell you how good the ranking is on real anime artwork, and it was
written by the same person who wrote the ranker. `tools/real_eval.py` is the process for the real thing.

**Status: the tool is built and tested on tiny made-up data. It has NOT been run on real search results**: the machine
that built it can't reach the image sites. Until you run it, there are no real-result numbers, and none are claimed.

## What it measures
NDCG@10, MRR, P@10 (relevant = label ≥ 2), exact-character accuracy@10 and wrong-character rate@10 (for character
searches), and duplicate rate@10. Macro-averaged over queries with 95% bootstrap confidence intervals, and paired
differences against the order the app showed (with better/worse/same query counts).
It compares: the order shown (current ranker), the old ranker (rebuilt from the saved fields), and any weight variants
(`tools/variants.json`, re-scored from the saved signals).

## Queries
`tools/real_queries.json`: 33 queries. 14 for **Mimi (Typh)** (her tag with 12 different modifiers, plus two free-text
spellings), 13 for **characters with similar names** (each lists what it might be confused with: Tachikawa Mimi,
Rin/Rin, Rem/Ram, Saber/Saber Alter, Yor/Anya, Frieren/Fern…), 6 free descriptions. All searched with adult content off.
Tag spellings are standard Danbooru tags written from memory; if one finds nothing, fix the tag in the file.

## Procedure
1. Start Trinity normally (your real sources, your keys). `python tools/real_eval.py collect --base http://127.0.0.1:<port> --out evalrun`
   (about 3 pages per query; it waits between queries; queries that return nothing are listed).
2. `python tools/real_eval.py sheet --out evalrun` writes `evalrun/label.html`. Open it with the app still running.
   Pictures appear in **random order with no rank, score, site or reason**. Label each:
   * **3** exactly what was asked, good picture · **2** matches, with flaws · **1** related (right character, wrong
     extras, or similar subject) · **0** not what was asked / wrong character.
   * For character searches: *Exactly this character?* yes / no / unsure.
   * *Same picture as #N* for copies/resizes/crops of one another.
   Label **before** looking at `results.json` or the app's ordering, and ideally not the person who tuned the ranker.
   Progress is kept in the browser; **Export labels.json** into `evalrun/`.
3. `python tools/real_eval.py score --out evalrun --variants tools/variants.json`.
   It prints "NOT ENOUGH DATA" unless ≥ 30 queries have usable labels, ≥ 10 of them Mimi (Typh), and ≥ 95% of every
   top-10 is labelled.

## Rules for changing the ranker afterwards
* Change a weight only if the paired difference vs the current order is positive with a 95% interval that excludes 0
  on the pooled queries **and** it does not make Mimi or similar-name groups worse.
* Split the queries: choose on half, confirm on the other half you did not look at.
* Don't use the synthetic benchmark to justify a change that the real data doesn't support.

## Limits
Pooled judgements: only pictures the app surfaced are labelled (search recall isn't measured). One labeller means labels
carry that person's taste (a second labeller on a sample would let you measure agreement). Sources change daily, so
a run is a snapshot; keep `results.json` with the report.

## Semantic (image-text) ranking
Stays **off by default** and optional (Settings → "Match pictures to your words"). It has only been validated on
synthetic data and a toy model. Do not switch it on by default until `score` shows, on real labels, a positive paired
NDCG/exact-character difference with a CI above zero when run with the semantic signal included.


## Strict No-AI and Similar Look
`tools/eval_detectors.py` measures the two optional image models on pictures *you* provide with trustworthy labels:

* `noai DIR` with `DIR/ai/<group>/*` and `DIR/human/<group>/*`: recall and false-positive rate per threshold (Wilson 95%
  intervals), AUC, the threshold that gives a 1% / 5% false-positive rate, and false positives **per group** (artist, style,
  source), since an average can hide one style that always trips the detector. It recommends "hide" only with
  ≥ 200 human-drawn pictures from ≥ 10 groups and ≥ 50% recall at a 1% false-positive rate.
* `look DIR` with `DIR/<artist or style>/*`: top-1 and recall@10 of "nearest picture is by the same artist/style", MAP, a random
  baseline, and the most confused pairs. Needs ≥ 8 groups of ≥ 6 pictures.

Known numbers so far (from the original development, 60 anime pictures, threshold 0.8): 15/20 AI pictures caught,
6/40 human-drawn wrongly flagged (a 15% false-positive rate, interval roughly 7-29%). That is far too high for hiding,
so **Strict No-AI stays off by default, and "mark" (an "AI?" badge) is the default when it is switched on**; the "hide"
option now says it will hide some human-drawn pictures. No larger evaluation was possible where this was built (no
labelled anime images with reliable provenance); the tool is tested only on stub models.
