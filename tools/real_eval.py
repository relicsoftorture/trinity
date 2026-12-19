#!/usr/bin/env python3
"""Evaluate Trinity's ranking on REAL search results, with relevance labels a person assigns blind.

    python tools/real_eval.py collect --base http://127.0.0.1:8765 --out evalrun        # needs the app running + internet
    python tools/real_eval.py sheet   --out evalrun                                      # writes evalrun/label.html
    #  open label.html in a browser (with the app still running), label every picture, press Export -> labels.json
    python tools/real_eval.py score   --out evalrun [--variants tools/variants.json]

Why it is built this way
  * collect  runs the real queries in tools/real_queries.json through the app's real search (real sources, real
    network) and saves each query's results with their ranking signals. Nothing is simulated.
  * sheet    shows the pictures to a person in a RANDOM order with no rank, score, site name or reason, so the
    labels cannot be influenced by the ranking algorithm. Labels: relevance 0-3 (see docs/REAL-EVAL.md),
    "is it exactly the searched character" yes/no/unsure, and "same picture as another one" duplicates.
  * score    computes NDCG@10, MRR, P@10, exact-character accuracy@10, wrong-character rate@10 and duplicate rate@10
    for the order the app showed, for the old ranker, and for any weight variants (re-scored from the saved
    signals), macro-averaged over queries with bootstrap confidence intervals and paired differences.
    It says plainly when there are too few queries/labels for conclusions.

Pooling note: only pictures the app surfaced get labelled, so recall of the search itself isn't measured, only how
well a ranking orders what was found (the standard "pooled judgements" limitation).
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import random
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
K = 10
MIN_QUERIES, MIN_MIMI, MIN_LABELLED = 30, 10, 0.95


def key(p: dict) -> str:
    return f"{p['source']}:{p['id']}"


# ------------------------------------------------------------------ collect

def collect(base: str, queries: list[dict], pages: int, out: Path, client=None, modes=("match",), sleep: float = 1.0) -> dict:
    import httpx
    own = client is None
    client = client or httpx.Client(base_url=base, timeout=120)
    run = {"collected": time.strftime("%Y-%m-%d %H:%M:%S"), "base": base, "pages": pages, "queries": []}
    try:
        for q in queries:
            for mode in modes:
                rec = {**{k: q.get(k) for k in ("id", "group", "tags", "chars", "confusable", "text")}, "mode": mode,
                       "results": [], "errors": [], "notes": []}
                try:
                    r = client.post("/api/search", json={"tags": q["tags"], "nsfw": False, "mode": mode})
                    r.raise_for_status()
                    res, seen = r.json(), set()
                    for page in range(pages):
                        for p in res.get("results", []):
                            if key(p) not in seen:
                                seen.add(key(p))
                                rec["results"].append(p)
                        rec["errors"] += res.get("errors", [])
                        if res.get("done") or page == pages - 1:
                            break
                        res = client.get(f"/api/search/{res['id']}/more").json()
                except Exception as e:  # noqa: BLE001 - record and carry on with the other queries
                    rec["errors"].append(f"{type(e).__name__}: {e}")
                rec["errors"] = list(dict.fromkeys(rec["errors"]))
                run["queries"].append(rec)
                time.sleep(sleep)
    finally:
        if own:
            client.close()
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(run), encoding="utf-8")
    return run


# ------------------------------------------------------------------ the blind labelling sheet

def sheet(run: dict, out_html: Path, base: str, seed: int = 7) -> int:
    items = []
    for q in run["queries"]:
        if q.get("mode", "match") != "match" and any(x["id"] == q["id"] and x.get("mode") == "match" for x in run["queries"]):
            continue
        rows = list(q["results"])
        random.Random(f"{seed}:{q['id']}").shuffle(rows)                  # order carries no ranking information
        items.append({"qid": q["id"], "query": q.get("text") or " ".join(t.replace("_", " ") for t in q["tags"]),
                      "tags": q["tags"], "chars": q.get("chars") or [], "confusable": q.get("confusable") or [],
                      "rows": [{"k": hashlib.sha1(key(p).encode()).hexdigest()[:12], "real": key(p),
                                "img": p.get("grid_url") or p.get("preview_url") or "", "big": p.get("sample_url") or p.get("file_url") or ""}
                               for p in rows]})
    page = _SHEET.replace("__DATA__", json.dumps(items).replace("</", "<\\/")).replace("__BASE__", json.dumps(base))
    out_html.write_text(page, encoding="utf-8")
    return sum(len(i["rows"]) for i in items)


_SHEET = """<!doctype html><meta charset="utf-8"><title>Label pictures</title>
<style>body{font:14px system-ui;margin:16px;background:#111;color:#eee}h2{margin:28px 0 4px}.q{color:#9cf}.g{display:flex;flex-wrap:wrap;gap:10px}
.c{width:230px;background:#1c1c1c;padding:6px;border-radius:6px}.c img{width:100%;height:230px;object-fit:contain;background:#000;cursor:zoom-in}
.c label{display:block;margin:2px 0}.c.done{outline:2px solid #3a6}small{color:#999}button{padding:6px 12px}</style>
<h1>Label pictures</h1>
<p>For each picture choose how well it matches the search. You can't see how any picture was ranked, and shouldn't try to guess.</p>
<ul><small><li><b>3</b> exactly what was asked for (right character, all the requested things), good picture</li>
<li><b>2</b> matches the request; flaws (small, crowded, the character is small or only partly shown)</li>
<li><b>1</b> related (right character but not the requested things, or a similar subject)</li>
<li><b>0</b> not what was asked for (wrong character, unrelated)</li></small></ul>
<p>"Exactly this character?" only appears for character searches. "Same picture as" = a copy or resize/crop of another one in the same list.</p>
<button id="exp">Export labels.json</button> <span id="prog"></span><div id="root"></div>
<script>
const DATA=__DATA__, BASE=__BASE__, store=JSON.parse(localStorage.getItem("trinity-labels")||"{}");
const root=document.getElementById("root");
function save(){ localStorage.setItem("trinity-labels",JSON.stringify(store)); prog(); }
function prog(){ let n=0,t=0; DATA.forEach(q=>q.rows.forEach(r=>{t++; if((store[q.qid]||{})[r.real]&&store[q.qid][r.real].rel!=null) n++;})); document.getElementById("prog").textContent=n+" / "+t+" labelled"; }
DATA.forEach(q=>{
  const h=document.createElement("h2"); h.innerHTML="<span class=q>"+q.query.replace(/</g,"&lt;")+"</span> <small>"+(q.chars.length?"character: "+q.chars.join(", ")+(q.confusable.length?" &middot; NOT: "+q.confusable.join(", "):""):"")+"</small>"; root.appendChild(h);
  const g=document.createElement("div"); g.className="g"; root.appendChild(g);
  q.rows.forEach((r,i)=>{
    const L=((store[q.qid]=store[q.qid]||{})[r.real]=store[q.qid][r.real]||{}); const d=document.createElement("div"); d.className="c";
    const dupOpts=q.rows.map((x,j)=>j!==i?"<option value=\\""+x.real+"\\">#"+(j+1)+"</option>":"").join("");
    d.innerHTML="<img loading=lazy src=\\""+BASE+"/img?u="+encodeURIComponent(r.img)+"\\" title=\\"#"+(i+1)+"\\">"+
      "<div>#"+(i+1)+"</div><div>"+[3,2,1,0].map(v=>"<label><input type=radio name=r"+q.qid+i+" value="+v+(L.rel===v?" checked":"")+"> "+v+"</label>").join(" ")+"</div>"+
      (q.chars.length?"<div>Exactly this character? <select data-f=char><option value=''>-</option><option>yes</option><option>no</option><option>unsure</option></select></div>":"")+
      "<div>Same picture as <select data-f=dup><option value=''>none</option>"+dupOpts+"</select></div>";
    d.querySelectorAll("input[type=radio]").forEach(x=>x.onchange=()=>{L.rel=+x.value; d.classList.add("done"); save();});
    d.querySelectorAll("select").forEach(s=>{ const f=s.dataset.f; if(L[f]) s.value=L[f]; s.onchange=()=>{ L[f]=s.value||null; save(); }; });
    d.querySelector("img").onclick=()=>window.open(BASE+"/img?u="+encodeURIComponent(r.big||r.img));
    if(L.rel!=null) d.classList.add("done"); g.appendChild(d);
  });
});
document.getElementById("exp").onclick=()=>{ const labels={}; DATA.forEach(q=>{ labels[q.qid]={}; q.rows.forEach(r=>{ const L=store[q.qid][r.real]; if(L&&L.rel!=null) labels[q.qid][r.real]={rel:L.rel,char:L.char||null,dup_of:L.dup||null}; }); });
  const a=document.createElement("a"); a.href=URL.createObjectURL(new Blob([JSON.stringify({labeller:"person",exported:new Date().toISOString(),labels},null,1)],{type:"application/json"})); a.download="labels.json"; a.click(); };
prog();
</script>"""


# ------------------------------------------------------------------ metrics

def dcg(gains):
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains))


def query_metrics(order: list[dict], lab: dict, has_chars: bool) -> dict | None:
    """order: posts in ranked order; lab: key -> {rel, char, dup_of}. Unlabelled counts as unknown (reported via coverage)."""
    rel = lambda p: (lab.get(key(p)) or {}).get("rel")
    top = order[:K]
    gains_all = sorted((rel(p) for p in order if rel(p) is not None), reverse=True)
    if not top or not gains_all or gains_all[0] == 0:
        return None                                   # nothing relevant exists in the pool: no information
    ideal = dcg(gains_all[:K])
    m = {"ndcg": dcg([rel(p) or 0 for p in top]) / ideal}
    m["mrr"] = next((1 / (i + 1) for i, p in enumerate(order) if (rel(p) or 0) >= 2), 0.0)
    m["p10"] = sum(1 for p in top if (rel(p) or 0) >= 2) / len(top)
    shown, dups = set(), 0
    for p in top:
        info, k = lab.get(key(p)) or {}, key(p)
        if info.get("dup_of") in shown or (p.get("md5") and ("md5", p["md5"]) in shown):
            dups += 1
        shown.add(k)
        if p.get("md5"):
            shown.add(("md5", p["md5"]))
    m["dup_rate"] = dups / len(top)
    if has_chars:
        chars = [(lab.get(key(p)) or {}).get("char") for p in top]
        known = [c for c in chars if c in ("yes", "no")]
        if known:
            m["exact_char"] = sum(1 for c in known if c == "yes") / len(known)
            m["wrong_char"] = sum(1 for c in known if c == "no") / len(known)
    m["coverage"] = sum(1 for p in top if rel(p) is not None) / len(top)
    return m


def rescore(p: dict, exp: float, floor: float, weights: dict) -> float:
    sig = (p.get("rank") or {}).get("signals") or {}
    q = sum(w * sig.get(k, 0.5) for k, w in weights.items())
    return max(sig.get("relevance", 0.0), 0.0) ** exp * (floor + (1 - floor) * q)


def orders(rec: dict, variants: dict) -> dict[str, list[dict]]:
    """The saved results in the order the app showed them, the old ranker's order, and each weight variant's."""
    posts = rec["results"]
    out = {"shown": posts}
    sys.path.insert(0, str(ROOT))
    from puppytrinity import ranking, sources
    out["legacy"] = sorted(posts, key=lambda p: -ranking.quality_legacy(_to_post(p, sources)))
    exp, floor, w = ranking.MODES["match"]
    for name, ch in variants.items():
        ww = {k: max(0.0, v + ch.get("w", {}).get(k, 0.0)) for k, v in w.items()}
        out[name] = sorted(posts, key=lambda p: -rescore(p, ch.get("exp", exp), ch.get("floor", floor), ww))
    return out


def _to_post(d: dict, sources):
    site = d.get("site") or {}
    p = sources.Post(source=d["source"], id=d["id"], post_url="", preview_url=d.get("preview_url", ""), sample_url=d.get("sample_url", ""),
                     file_url=d.get("file_url", ""), md5=d.get("md5", ""), rating=d.get("rating", "g"), tags=set(d.get("tags", [])),
                     artists=d.get("artists", []), width=d.get("width", 0), height=d.get("height", 0), score=d.get("score", 0),
                     created_ts=d.get("created_ts", 0), favs=d.get("favs"), also_on=d.get("also_on", []),
                     missing_tags=d.get("missing", []), site_rank=site.get("rank"), site_n=site.get("n") or 0,
                     rank_hint=site.get("hint"), tagged=site.get("tagged", True))
    return p


def bootstrap(values: list[float], n: int = 2000, seed: int = 11) -> tuple[float, float]:
    rng = random.Random(seed)
    means = sorted(statistics.mean(rng.choices(values, k=len(values))) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n) - 1]


def score(run: dict, labels: dict, variants: dict | None = None) -> dict:
    lab_all = labels["labels"] if "labels" in labels else labels
    per: dict[str, dict[str, dict[str, float]]] = {}          # ranker -> query id -> metrics
    meta = {}
    for rec in run["queries"]:
        if rec.get("mode", "match") != "match" or not rec["results"]:
            continue
        lab = lab_all.get(rec["id"]) or {}
        has_chars = bool(rec.get("chars"))
        for name, order in orders(rec, variants or {}).items():
            m = query_metrics(order, lab, has_chars)
            if m:
                per.setdefault(name, {})[rec["id"]] = m
                meta[rec["id"]] = rec.get("group", "")
    n_q = len(per.get("shown", {}))
    n_mimi = sum(1 for q, g in meta.items() if g == "mimi" and q in per.get("shown", {}))
    cov = [m["coverage"] for m in per.get("shown", {}).values()]
    report = {"queries_scored": n_q, "mimi_queries": n_mimi, "mean_label_coverage_top10": statistics.mean(cov) if cov else 0.0,
              "valid": n_q >= MIN_QUERIES and n_mimi >= MIN_MIMI and (statistics.mean(cov) if cov else 0) >= MIN_LABELLED,
              "rankers": {}, "groups": {}}
    base = per.get("shown", {})
    for name, qs in per.items():
        row = {}
        for metric in ("ndcg", "mrr", "p10", "exact_char", "wrong_char", "dup_rate"):
            vals = [m[metric] for m in qs.values() if metric in m]
            if not vals:
                continue
            lo, hi = bootstrap(vals)
            row[metric] = {"mean": round(statistics.mean(vals), 4), "ci95": [round(lo, 4), round(hi, 4)], "n": len(vals)}
            if name != "shown":
                d = [qs[q][metric] - base[q][metric] for q in qs if q in base and metric in qs[q] and metric in base[q]]
                if d:
                    dlo, dhi = bootstrap(d)
                    row[metric]["vs_shown"] = {"diff": round(statistics.mean(d), 4), "ci95": [round(dlo, 4), round(dhi, 4)],
                                               "better": sum(x > 1e-9 for x in d), "worse": sum(x < -1e-9 for x in d), "same": sum(abs(x) <= 1e-9 for x in d)}
        report["rankers"][name] = row
    for g in sorted(set(meta.values())):
        qs = [q for q, gg in meta.items() if gg == g and q in base]
        report["groups"][g] = {"queries": len(qs), **{m: round(statistics.mean(base[q][m] for q in qs if m in base[q]), 4)
                                                      for m in ("ndcg", "mrr", "p10", "exact_char", "dup_rate")
                                                      if any(m in base[q] for q in qs)}}
    return report


def format_report(r: dict) -> str:
    L = [f"queries scored: {r['queries_scored']} (Mimi {r['mimi_queries']}), label coverage of top-10: {r['mean_label_coverage_top10']:.0%}"]
    L.append("RESULT IS VALID FOR CONCLUSIONS" if r["valid"] else
             f"NOT ENOUGH DATA for conclusions (need >= {MIN_QUERIES} labelled queries, >= {MIN_MIMI} Mimi (Typh) queries and >= {MIN_LABELLED:.0%} of the top-10 labelled). Treat as a smoke test.")
    for name, row in r["rankers"].items():
        L.append(f"\n[{name}]")
        for m, v in row.items():
            s = f"  {m:11s} {v['mean']:.3f}  95% CI [{v['ci95'][0]:.3f}, {v['ci95'][1]:.3f}]  n={v['n']}"
            if "vs_shown" in v:
                d = v["vs_shown"]
                s += f"   vs shown {d['diff']:+.3f} [{d['ci95'][0]:+.3f}, {d['ci95'][1]:+.3f}]  better {d['better']} / worse {d['worse']} / same {d['same']}"
            L.append(s)
    L.append("\nby query group (order shown):")
    for g, v in r["groups"].items():
        L.append(f"  {g:14s} " + "  ".join(f"{k}={x}" for k, x in v.items()))
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["collect", "sheet", "score"])
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--out", default="evalrun")
    ap.add_argument("--queries", default=str(ROOT / "tools" / "real_queries.json"))
    ap.add_argument("--pages", type=int, default=3)
    ap.add_argument("--labels")
    ap.add_argument("--variants", help="JSON {name: {w: {signal: delta}, exp: n, floor: n}}")
    a = ap.parse_args(argv)
    out = Path(a.out)
    if a.cmd == "collect":
        qs = json.loads(Path(a.queries).read_text(encoding="utf-8"))["queries"]
        run = collect(a.base, qs, a.pages, out)
        bad = [q["id"] for q in run["queries"] if not q["results"]]
        print(f"collected {sum(len(q['results']) for q in run['queries'])} results for {len(run['queries'])} queries into {out}/results.json"
              + (f"; NO results for: {', '.join(bad)}" if bad else ""))
    elif a.cmd == "sheet":
        run = json.loads((out / "results.json").read_text(encoding="utf-8"))
        n = sheet(run, out / "label.html", a.base)
        print(f"{n} pictures to label -> {out / 'label.html'} (keep the app running while you label; press Export when done)")
    else:
        run = json.loads((out / "results.json").read_text(encoding="utf-8"))
        labels = json.loads(Path(a.labels or out / "labels.json").read_text(encoding="utf-8"))
        variants = json.loads(Path(a.variants).read_text(encoding="utf-8")) if a.variants else {}
        rep = score(run, labels, variants)
        (out / "report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
        print(format_report(rep))


if __name__ == "__main__":
    main()
