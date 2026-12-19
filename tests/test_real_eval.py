"""tools/real_eval.py: the metrics are right, the label sheet is blind, collection works against the app's API.
(These test the TOOL on tiny made-up data. They are not an evaluation of the ranking: that needs real results.)"""
import json
import math
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import real_eval as R  # noqa: E402
from puppytrinity.sources import Post  # noqa: E402


def post(i, source="danbooru", **kw):
    p = Post(source=source, id=str(i), post_url="", preview_url=f"https://x/p{i}", sample_url=f"https://x/s{i}", file_url=f"https://x/f{i}",
             md5=kw.pop("md5", f"m{i}"), rating="g", tags=set(kw.pop("tags", {"1girl"})), score=kw.pop("score", i), width=1200, height=1600, **kw)
    j = p.to_json()
    j["rank"] = {"signals": {"relevance": kw.get("rel", 0.9), "visual": 0.8, "popularity": 0.1 * i % 1, "reliability": 1.0, "taste": 0.5}, "reasons": []}
    return j


def rec(qid, posts, group="mimi", chars=("c",)):
    return {"id": qid, "group": group, "tags": ["c"], "chars": list(chars), "confusable": [], "mode": "match", "results": posts, "errors": []}


def test_metrics_match_hand_computation():
    ps = [post(i) for i in range(1, 6)]
    lab = {R.key(ps[0]): {"rel": 1, "char": "no"}, R.key(ps[1]): {"rel": 3, "char": "yes"},
           R.key(ps[2]): {"rel": 2, "char": "yes"}, R.key(ps[3]): {"rel": 0, "char": "no"},
           R.key(ps[4]): {"rel": 3, "char": "yes", "dup_of": R.key(ps[1])}}
    m = R.query_metrics(ps, lab, True)
    gains = [1, 3, 2, 0, 3]
    ideal = sorted(gains, reverse=True)
    dcg = lambda g: sum((2 ** x - 1) / math.log2(i + 2) for i, x in enumerate(g))
    assert m["ndcg"] == pytest.approx(dcg(gains) / dcg(ideal))
    assert m["mrr"] == pytest.approx(1 / 2)                              # first rel>=2 is rank 2
    assert m["p10"] == pytest.approx(3 / 5)
    assert m["exact_char"] == pytest.approx(3 / 5) and m["wrong_char"] == pytest.approx(2 / 5)
    assert m["dup_rate"] == pytest.approx(1 / 5) and m["coverage"] == 1.0


def test_identical_md5_counts_as_duplicate_and_unlabelled_lowers_coverage():
    a, b, c = post(1, md5="same"), post(2, md5="same"), post(3)
    lab = {R.key(a): {"rel": 3}, R.key(b): {"rel": 3}}
    m = R.query_metrics([a, b, c], lab, False)
    assert m["dup_rate"] == pytest.approx(1 / 3) and m["coverage"] == pytest.approx(2 / 3)


def test_query_with_nothing_relevant_is_skipped_not_scored_zero():
    ps = [post(1), post(2)]
    assert R.query_metrics(ps, {R.key(p): {"rel": 0} for p in ps}, False) is None


def test_bootstrap_ci_contains_mean_and_is_deterministic():
    v = [0.2, 0.4, 0.6, 0.8, 1.0, 0.5, 0.3]
    lo, hi = R.bootstrap(v)
    assert lo <= sum(v) / len(v) <= hi and R.bootstrap(v) == (lo, hi)


def make_run(n_queries=3, n_posts=12):
    run, labels = {"queries": []}, {}
    for q in range(n_queries):
        ps = [post(q * 100 + i, tags={"1girl", "c"}) for i in range(1, n_posts + 1)]
        run["queries"].append(rec(f"q{q}", ps, group="mimi" if q % 2 == 0 else "similar_name"))
        labels[f"q{q}"] = {R.key(p): {"rel": 3 if i % 3 == 0 else 1, "char": "yes" if i % 3 == 0 else "no"} for i, p in enumerate(ps)}
    return run, {"labels": labels}


def test_score_runs_all_rankers_and_refuses_to_call_small_runs_valid():
    run, labels = make_run()
    variants = {"floor 0.6": {"floor": 0.6}, "no popularity": {"w": {"popularity": -0.4}}}
    rep = R.score(run, labels, variants)
    assert set(rep["rankers"]) == {"shown", "legacy", "floor 0.6", "no popularity"}
    assert rep["queries_scored"] == 3 and rep["valid"] is False
    d = rep["rankers"]["legacy"]["ndcg"]["vs_shown"]
    assert d["better"] + d["worse"] + d["same"] == 3
    text = R.format_report(rep)
    assert "NOT ENOUGH DATA" in text and "95% CI" in text
    assert set(rep["groups"]) == {"mimi", "similar_name"}


def test_valid_only_with_enough_queries_mimi_and_labels():
    run, labels = make_run(n_queries=32, n_posts=10)
    assert R.score(run, labels)["valid"] is True
    # drop most labels: coverage falls below the bar
    for q in list(labels["labels"])[:20]:
        labels["labels"][q] = dict(list(labels["labels"][q].items())[:3])
    assert R.score(run, labels)["valid"] is False


def test_sheet_is_blind_and_shuffled(tmp_path):
    ps = [post(i, source=s, tags={"1girl", "mimi_(typh)"}) for i, s in zip(range(1, 9), ["danbooru", "e621", "gelbooru", "konachan"] * 2)]
    for i, p in enumerate(ps):
        p["rank"]["reasons"] = [f"Exact character {i}"]
        p["score"] = 500 + i
    run = {"queries": [rec("q1", ps)]}
    out = tmp_path / "label.html"
    R.sheet(run, out, "http://127.0.0.1:8765")
    page = out.read_text(encoding="utf-8")
    data = json.loads(page.split("const DATA=")[1].split(", BASE=")[0])
    rows = data[0]["rows"]
    assert sorted(r["real"] for r in rows) == sorted(R.key(p) for p in ps)
    assert [r["real"] for r in rows] != [R.key(p) for p in ps]            # not in ranked order
    for r in rows:
        assert set(r) == {"k", "real", "img", "big"}                      # only picture links + id: no score/site/reason
    shown_text = page.split("<script>")[0]
    for leak in ("Exact character", "danbooru", "e621", "score", "popularity"):
        assert leak not in shown_text
    assert R.sheet(run, tmp_path / "again.html", "http://127.0.0.1:8765") == len(ps)
    again = json.loads((tmp_path / "again.html").read_text().split("const DATA=")[1].split(", BASE=")[0])
    assert again == data                                                   # seeded: the same order every time


def test_collect_pages_through_the_apps_api_and_survives_errors(tmp_path):
    batches = {"s1": [post(1), post(2)], "s2": [post(2), post(3)]}

    def handler(request: httpx.Request):
        if request.method == "POST":
            body = json.loads(request.content)
            if body["tags"] == ["bad"]:
                return httpx.Response(500, text="boom")
            return httpx.Response(200, json={"id": "s1", "results": batches["s1"], "done": False, "errors": ["Site: slow"]})
        return httpx.Response(200, json={"id": "s2", "results": batches["s2"], "done": True, "errors": []})
    client = httpx.Client(base_url="http://app", transport=httpx.MockTransport(handler))
    qs = [{"id": "a", "group": "g", "tags": ["x"], "chars": []}, {"id": "b", "group": "g", "tags": ["bad"], "chars": []}]
    run = R.collect("http://app", qs, pages=3, out=tmp_path, client=client, sleep=0)
    a, b = run["queries"]
    assert [R.key(p) for p in a["results"]] == ["danbooru:1", "danbooru:2", "danbooru:3"]      # de-duplicated across pages
    assert a["errors"] == ["Site: slow"] and b["results"] == [] and "HTTPStatusError" in b["errors"][0]
    assert json.loads((tmp_path / "results.json").read_text())["queries"][0]["id"] == "a"


def test_the_shipped_query_set_meets_the_brief():
    qs = json.loads((Path(R.ROOT) / "tools" / "real_queries.json").read_text())["queries"]
    assert len(qs) >= 30 and len({q["id"] for q in qs}) == len(qs)
    mimi = [q for q in qs if q["group"] == "mimi"]
    assert len(mimi) >= 12 and all(q["chars"] == ["mimi_(typh)"] for q in mimi)
    sim = [q for q in qs if q["group"] == "similar_name"]
    assert len(sim) >= 10 and all(q.get("confusable") for q in sim)
    assert all(q["tags"] for q in qs)


def test_variants_file_loads_and_rescoring_changes_the_order():
    variants = json.loads((Path(R.ROOT) / "tools" / "variants.json").read_text())
    assert variants
    run, _ = make_run(1, 8)
    out = R.orders(run["queries"][0], variants)
    assert set(out) == {"shown", "legacy", *variants} and all(len(v) == 8 for v in out.values())
