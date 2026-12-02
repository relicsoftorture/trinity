"""Live benchmark for description -> tags (queries Danbooru's public tag API).

    python tests/eval_interpret.py            # summary + failures
    python tests/eval_interpret.py -v         # every query
    python tests/eval_interpret.py --holdout  # held-out queries (never tuned on)

Scores each query as an exact match when the tags (and exclusions) equal what a person
means; also reports per-tag precision and recall. Not part of the offline test suite.
"""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("PUPPYTRINITY_HOME", tempfile.mkdtemp(prefix="puppytrinity-eval-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from puppytrinity import tags  # noqa: E402


def score(item: dict, res: dict) -> tuple[bool, int, int, int, list[str], list[str]]:
    got = [t["name"] for t in res["tags"]]
    got_ex = sorted(t["name"] for t in res.get("exclude", []))
    ok_extra = set(item.get("ok_extra", []))
    want = [w if isinstance(w, list) else [w] for w in item["tags"]]
    hit, used = 0, set()
    for alts in want:
        m = next((a for a in alts if a in got and a not in used), None)
        if m:
            hit += 1
            used.add(m)
    wrong = [g for g in got if g not in used and g not in ok_extra]
    ex_ok = got_ex == sorted(item.get("exclude", []))
    exact = hit == len(want) and not wrong and ex_ok
    return exact, hit, len(want), len(wrong), wrong, [a[0] for a in want if not any(x in got for x in a)]


async def main(verbose: bool) -> None:
    raw = json.loads((Path(__file__).parent / "eval_queries.json").read_text(encoding="utf-8"))
    data = raw["holdout"] if "--holdout" in sys.argv else raw["queries"]
    n_exact = tp = want_total = wrong_total = 0
    async with httpx.AsyncClient() as c:
        for item in data:
            await asyncio.sleep(1.0)      # stay well under Danbooru's anonymous rate limit
            res = await tags.interpret(c, item["q"])
            exact, hit, want, wrong, wrong_list, missing = score(item, res)
            n_exact += exact
            tp += hit
            want_total += want
            wrong_total += wrong
            if verbose or not exact:
                got = [t["name"] for t in res["tags"]] + ["-" + t["name"] for t in res.get("exclude", [])]
                print(f"{'OK ' if exact else 'BAD'} {item['q']!r:52} -> {got}"
                      + (f"  missing={missing}" if missing else "") + (f"  wrong={wrong_list}" if wrong_list else ""))
    prec = tp / max(1, tp + wrong_total)
    print(f"\nexact: {n_exact}/{len(data)} ({100 * n_exact / len(data):.0f}%)   "
          f"tag recall: {100 * tp / want_total:.0f}%   tag precision: {100 * prec:.0f}%")


if __name__ == "__main__":
    asyncio.run(main("-v" in sys.argv))
