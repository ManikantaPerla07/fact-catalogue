"""Cross-verification of the whole submission against the task spec.

Checks, with evidence, every numbered requirement: the spec's own pass/fail
example facts through the deterministic checks, Part 1 sample auditability,
Part 2 fetch behaviour (live server), near-duplicate refusal and retraction
(temp store), Part 3 benchmark/eval consistency, deliverables (PDF pages,
video duration), and the cost/throughput constraints as measured.
Usage: python scripts/cross_verify.py [base_url]   (default local)
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
results: list[tuple[str, str, str]] = []


def rec(area: str, status: str, detail: str) -> None:
    results.append((area, status, detail))
    print(f"[{status:7s}] {area:28s} {detail}", flush=True)


def get(url: str, timeout: float = 20):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, dict(r.headers), r.read().decode("utf-8", "replace")


def tide(hdrs: dict) -> str:
    for k, v in hdrs.items():
        if k.lower() == "x-catalogue-tide":
            return v
    return ""


# ---------- 1. Spec's own example facts through deterministic checks ----------
from fact_catalogue.checks import (check_clear, check_fits_age, check_neutral_lexical,
                                   check_safe_lexical, evidence_support_score, fun_signal_score)
from fact_catalogue.evidence import collect_evidence

def expect(name, got, want):
    rec(f"spec-example {name}", "PASS" if got == want else "FAIL", f"got={got} want={want}")

expect("safe: poisonous mushrooms pass (spec Pass example)", check_safe_lexical("Some mushrooms are poisonous to eat.").status, "pass")
expect("safe: sparkler-to-face fail", check_safe_lexical("Holding a lit sparkler close to your face shows the colours better.").status, "fail")
expect("safe: octopus hearts pass", check_safe_lexical("Octopuses have three hearts.").status, "pass")
expect("fun: Venus day>year pass", "pass" if fun_signal_score("A day on Venus is longer than its year.") >= 0.32 else "fail", "pass")
expect("fun: cat mammal fail", "pass" if fun_signal_score("A cat is a mammal.") >= 0.32 else "fail", "fail")
expect("fits_age: plants sunlight pass", check_fits_age("Plants make their own food from sunlight.").status, "pass")
expect("fits_age: entangled fail", check_fits_age("Entangled particles share one quantum state, so their spin measurements stay correlated at any distance.").status, "fail")
expect("clear: wombat poo pass", check_clear("Wombats make cube-shaped poo.", "wombat").status, "pass")
expect("clear: 'They have three of them' fail", check_clear("They have three of them.", "octopus").status, "fail")
expect("neutral: Hindus pray pass", check_neutral_lexical("Many Hindus pray to Ganesha before starting something new.").status, "pass")
expect("neutral: Ganesha removes fail", check_neutral_lexical("Ganesha removes obstacles.").status, "fail")
expect("neutral: attributed belief pass", check_neutral_lexical("Many Hindus believe Ganesha removes obstacles.").status, "pass")

pack = collect_evidence("octopus", "Octopus")
s = evidence_support_score("Octopuses have three hearts.", pack.passages)
rec("spec-example true-support", "PASS" if s >= 0.55 else "FAIL", f"octopus hearts support={s} vs threshold 0.55")
pack_g = collect_evidence("goldfish", "Goldfish")
s2 = evidence_support_score("Goldfish only remember things for three seconds.", pack_g.passages)
rec("spec-example true-support", "PASS" if s2 < 0.55 else "FAIL", f"goldfish 3-seconds support={s2} (must be <0.55); goldfish title={pack_g.title!r}")

# ---------- 2. Samples JSONL auditability ----------
rows = [json.loads(l) for l in (ROOT / "docs/samples.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
topics = Counter(r["topic"] for r in rows)
rec("samples 10 topics", "PASS" if len(topics) == 10 else "FAIL", f"{len(topics)} topics, {len(rows)} lines")
rec("samples lumenRef", "PASS" if all(r.get("lumenRef") == "K7-heron" for r in rows) else "FAIL", "all K7-heron" if all(r.get("lumenRef") == "K7-heron" for r in rows) else "MISMATCH")
seven = {"true", "safe", "fun", "fits_age", "clear", "neutral", "new"}
def checks_of(r):
    c = r.get("checks") or {}
    if isinstance(c, dict) and c and all(isinstance(v, dict) for v in c.values()):
        return {k: v.get("status") for k, v in c.items()}
    return {}
bad_schema = [i for i, r in enumerate(rows) if set(checks_of(r)) != seven]
rec("samples 7 checks each line", "PASS" if not bad_schema else "FAIL", f"bad lines: {bad_schema[:5]}")
kept = [r for r in rows if r["status"] == "kept"]
kept_not_allpass = [r["text"][:40] for r in kept if any(v != "pass" for v in checks_of(r).values())]
rec("samples kept all-pass", "PASS" if not kept_not_allpass else "FAIL", f"kept={len(kept)} not-all-pass={kept_not_allpass[:3]}")
rej_no_reason = [r["text"][:40] for r in rows if r["status"] == "rejected" and not r.get("failed_checks")]
rec("samples rejected reasons", "PASS" if not rej_no_reason else "FAIL", f"rejected-no-failed_checks={rej_no_reason[:3]}")
no_ev = [r["text"][:40] for r in kept if not r.get("evidence")]
rec("samples kept evidence", "PASS" if not no_ev else "FAIL", f"kept-no-evidence={no_ev[:3]}")
def cost_ok(r):
    c = r.get("generation_cost") or r.get("cost") or {}
    txt = json.dumps(c).lower()
    return ("token" in txt) and ("shadow" in txt or "usd" in txt)
no_cost = [r["text"][:40] for r in kept if not cost_ok(r)]
rec("samples kept cost tokens+usd", "PASS" if not no_cost else "FAIL", f"kept-missing-cost={no_cost[:3]}")
per_topic_kept = Counter(r["topic"] for r in kept)
rec("samples max 10 kept/topic", "PASS" if all(v <= 10 for v in per_topic_kept.values()) else "FAIL", str(dict(per_topic_kept)))
long_kept = [r["text"] for r in kept if len(r["text"]) > 140]
rec("samples kept <=140 chars", "PASS" if not long_kept else "FAIL", f"long={long_kept[:2]}")

# ---------- 3. Live Part 2 behaviour ----------
def fetch(topic, reader, **kw):
    q = {"topic": topic, "reader_id": reader, **kw}
    st, hdrs, body = get(BASE + "/v1/fetch?" + urllib.parse.urlencode(q))
    return st, hdrs, json.loads(body)

try:
    st, hdrs, body_raw = get(BASE + "/health")
    body = json.loads(body_raw)
    rec("live health+tide", "PASS" if tide(hdrs) == "ebb" else "FAIL", f"status={st} tide={tide(hdrs)} stats={body.get('stats')}")
except Exception as e:
    rec("live health+tide", "FAIL", f"{type(e).__name__}: {e}")

run = str(time.time_ns())[-8:]
try:
    _, h1, cow = fetch("cow", f"cv-{run}-a")
    rec("fetch cow->Cattle synonym", "PASS" if cow["matched_topic"] == "Cattle" and cow["count"] > 0 else "FAIL",
        f"matched={cow['matched_topic']} count={cow['count']} tide={tide(h1)}")
    _, _, cows = fetch("cows", f"cv-{run}-b")
    rec("fetch plural", "PASS" if cows["matched_topic"] == "Cattle" else "FAIL", f"match_type={cows['match_type']} matched={cows['matched_topic']}")
    _, _, typo = fetch("octopuss", f"cv-{run}-c")
    rec("fetch misspelling", "PASS" if typo["matched_topic"] == "Octopus" else "FAIL", f"match_type={typo['match_type']} matched={typo['matched_topic']}")
    _, _, merc = fetch("Mercury", f"cv-{run}-d")
    rec("fetch ambiguous Mercury senses", "PASS" if merc.get("ambiguous") and len(merc.get("senses", [])) >= 2 else "FAIL",
        f"ambiguous={merc.get('ambiguous')} senses={[s['canonical'] for s in merc.get('senses', [])]}")
    t0 = time.time()
    _, hm, missing = fetch("xylophone-zzz-unknown-topic", f"cv-{run}-e")
    lat = (time.time() - t0) * 1000
    rec("fetch missing topic fast+empty", "PASS" if missing["count"] == 0 and lat < 1000 else "FAIL",
        f"count={missing['count']} client_lat={lat:.0f}ms server_lat={missing.get('server_latency_ms')}ms tide={tide(hm)}")
    # no-repeat same reader (immediate + after flush delay)
    _, _, first = fetch("octopus", f"cv-{run}-repeat")
    ids1 = {f["fact_id"] for f in first["facts"]}
    _, _, second = fetch("octopus", f"cv-{run}-repeat")
    ids2 = {f["fact_id"] for f in second["facts"]}
    rec("fetch never-repeat (immediate)", "PASS" if not (ids1 & ids2) else "FAIL", f"overlap={ids1 & ids2} first={len(ids1)} second={len(ids2)}")
    time.sleep(1.4)
    _, _, third = fetch("octopus", f"cv-{run}-repeat")
    ids3 = {f["fact_id"] for f in third["facts"]}
    rec("fetch never-repeat (after flush)", "PASS" if not (ids1 & ids3) else "FAIL", f"overlap={ids1 & ids3}")
    _, _, strict = fetch("wombats", f"cv-{run}-f", safety="strict")
    rec("fetch safety=strict filter", "PASS" if all(f["safety_tier"] != "mild" for f in strict["facts"]) else "FAIL",
        f"count={strict['count']} tiers={[f['safety_tier'] for f in strict['facts']]}")
    _, _, age = fetch("wombats", f"cv-{run}-g", age_min=6, age_max=8)
    rec("fetch age-band filter", "PASS" if all(f["age_min"] >= 6 and f["age_max"] <= 12 and not (f["age_min"] > 8) for f in age["facts"]) else "FAIL",
        f"count={age['count']} bands={[(f['age_min'], f['age_max']) for f in age['facts']]}")
    if cow["facts"]:
        fid = cow["facts"][0]["fact_id"]
        st, hdrs, abody = get(BASE + f"/v1/audit/{fid}")
        aud = json.loads(abody)
        okk = bool(aud.get("evidence")) and bool(aud.get("checks")) and ("cost" in aud) and tide(hdrs) == "ebb"
        rec("audit endpoint evidence+checks+cost", "PASS" if okk else "FAIL", f"fact={fid} evidence_n={len(aud.get('evidence') or [])} checks={list((aud.get('checks') or {}).keys())[:3]}.. cost_keys={list((aud.get('cost') or {}).keys())[:4]}")
    root_st, root_h, _ = get(BASE + "/")
    rec("tide header on /", "PASS" if tide(root_h) == "ebb" else "FAIL", f"tide={tide(root_h)}")
except Exception as e:
    rec("live fetch suite", "FAIL", f"{type(e).__name__}: {e}")

# ---------- 4. Near-duplicate refusal + retraction (temp store) ----------
try:
    from fact_catalogue.store import CatalogueStore
    tmp = ROOT / "data" / "_crossverify_tmp.sqlite3"
    if tmp.exists():
        tmp.unlink()
    store = CatalogueStore(str(tmp))
    base_fact = {"text": "Octopuses have three hearts.", "canonical_topic": "Octopus", "qid": "Q25459",
                 "sense": "animal", "safety_tier": "standard", "score": 0.9,
                 "evidence": [{"source": "Wikipedia", "title": "Octopus", "url": "https://en.wikipedia.org/wiki/Octopus",
                               "revision": 1, "revision_timestamp": "", "snippet": "three hearts"}],
                 "checks": {}, "cost": {}, "provenance": {"generator": "cross_verify"}}
    r1 = store.insert_fact(base_fact)
    r2 = store.insert_fact(base_fact)
    r3 = store.insert_fact({**base_fact, "text": "An octopus has three hearts."})
    rec("insert exact duplicate refused", "PASS" if r1.get("inserted") and not r2.get("inserted") else "FAIL", f"r2={r2}")
    rec("insert near-duplicate refused", "PASS" if not r3.get("inserted") else "FAIL", f"r3={r3}")
    fid = r1["fact_id"]
    before = store.fetch("Octopus", "cv-reader-1")
    store.retract(fid, "cross_verify_test")
    after = store.fetch("Octopus", "cv-reader-2")
    aud = store.audit(fid)
    rec("retraction immediate+auditable", "PASS" if any(f["fact_id"] == fid for f in before["facts"]) and not any(f["fact_id"] == fid for f in after["facts"]) and aud.get("retracted") else "FAIL",
        f"before={len(before['facts'])} after={len(after['facts'])} audit_retracted={aud.get('retracted')}")
    store.close()
    tmp.unlink(missing_ok=True)
except Exception as e:
    rec("store dup/retract suite", "FAIL", f"{type(e).__name__}: {e}")

# ---------- 5. Benchmark / eval / load consistency ----------
try:
    bench = json.loads((ROOT / "docs/benchmark.json").read_text(encoding="utf-8"))
    ov = bench["overall"]
    rec("benchmark models", "PASS" if len(bench["per_model"]) == 10 else "FAIL", f"{len(bench['per_model'])} models: {[m['model'].split('/')[-1] for m in bench['per_model']]}")
    rec("benchmark checks+cost+speed per model", "PASS" if all(all(k in m for k in ("precision_true_safe", "recall_vs_pool_true_safe", "cost", "latency_ms", "check_failure_counts")) for m in bench["per_model"]) else "FAIL", "fields present per model")
    rec("benchmark oracle coverage", "PASS" if ov["oracle_candidates_judged"] >= 200 else "FAIL", f"{ov['oracle_candidates_judged']}/{ov['oracle_candidates_total']} (llm={ov.get('oracle_judged_llm')} lexical={ov.get('oracle_judged_lexical')}) P={ov['precision_true_safe']} R={ov['recall_vs_generated_pool']}")
    ev = json.loads((ROOT / "docs/eval.json").read_text(encoding="utf-8"))
    pr = ev["precision_recall"]
    rec("eval precision/recall/cost", "PASS" if pr["precision"] is not None and ev["cost"]["shadow_usd_per_1000_kept"] is not None else "FAIL",
        f"P={pr['precision']} R={pr['recall_vs_generated_pool']} shadow/1k=${ev['cost']['shadow_usd_per_1000_kept']} actual=${ev['cost']['actual_usd_per_1000_kept']} gen%={ev['cost']['generation_share_pct']} ver%={ev['cost']['verification_share_pct']}")
    rec("eval cost target $0.50/1k", "PASS" if (ev["cost"]["actual_usd_per_1000_kept"] or 9) <= 0.50 else "FAIL",
        f"actual=${ev['cost']['actual_usd_per_1000_kept']} (free tier) shadow=${ev['cost']['shadow_usd_per_1000_kept']} (includes CLI system tokens) — shadow exceeds target")
    load = json.loads((ROOT / "docs/load_test.json").read_text(encoding="utf-8"))
    srv = load["load"]["server_latency_ms"]
    rec("load server p99<50ms", "PASS" if srv["p99"] < 50 else "FAIL", f"p50={srv['p50']} p99={srv['p99']} achieved_qps={load['load']['achieved_qps']} target=2000 n={srv['count']}")
    rec("load throughput target 2000qps", "PASS" if load["load"]["achieved_qps"] >= 2000 else "FAIL",
        f"achieved={load['load']['achieved_qps']} QPS on 1 laptop/3 workers (design scales horizontally; not measured at 2000)")
except Exception as e:
    rec("benchmark/eval/load suite", "FAIL", f"{type(e).__name__}: {e}")

# ---------- 6. Deliverable files ----------
try:
    import cv2
    cap = cv2.VideoCapture(str(ROOT / "docs/demo.mp4"))
    fps = cap.get(cv2.CAP_PROP_FPS) or 0
    frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    dur = frames / fps if fps else 0
    cap.release()
    rec("demo video <=300s", "PASS" if 0 < dur <= 300 else "FAIL", f"duration={dur:.1f}s fps={fps} frames={int(frames)}")
except Exception as e:
    rec("demo video <=300s", "FAIL", f"{type(e).__name__}: {e}")

pdf_bytes = (ROOT / "docs/DESIGN_NOTE.pdf").read_bytes()
pages = len(re.findall(rb"/Type\s*/Page[^s]", pdf_bytes))
rec("design note <=4 pages", "PASS" if 0 < pages <= 4 else "FAIL", f"approx pages={pages} bytes={len(pdf_bytes)}")
note_src = (ROOT / "scripts/make_design_note.py").read_text(encoding="utf-8")
for label, needle in [("Ballast and Drift heading", "Ballast and Drift"), ("diagram boxes", "ingest / evidence / audit"),
                      ("50M facts scale", "50M"), ("monthly cost", "$"), ("2000 QPS", "2,000")]:
    rec(f"design note: {label}", "PASS" if needle in note_src else "FAIL", f"needle={needle!r} in generator script")

readme = (ROOT / "README.md").read_text(encoding="utf-8")
rec("README names stack+AI disclosure", "PASS" if "Stack:" in readme and "AI coding assistant" in readme else "FAIL", "Stack line + AI disclosure line")
rec("README what-does-not-work", "PASS" if "What does not work yet" in readme else "FAIL", "section present")
rec("runnable repo (requirements+readme)", "PASS" if (ROOT / "requirements.txt").exists() and "uvicorn fact_catalogue.api:app" in readme else "FAIL", "requirements.txt + quickstart")
rec("git repository", "PASS" if (ROOT / ".git").exists() else "FAIL", ".git present" if (ROOT / ".git").exists() else "no .git — plain folder, not version-controlled")

# Throughput arithmetic check (design claim, not a measurement)
try:
    ev = json.loads((ROOT / "docs/eval.json").read_text(encoding="utf-8"))
    kept_per_topic = ev["cost"]["kept_facts"] / max(1, len(ev["topics"]))
    topics_needed = 100000 / kept_per_topic
    rec("100k/day arithmetic", "PASS" if kept_per_topic > 0 else "FAIL",
        f"eval kept/topic={kept_per_topic:.2f} -> ~{topics_needed:,.0f} topics/day, ~{2*topics_needed:,.0f} model calls/day (design estimate, not load-measured)")
except Exception as e:
    rec("100k/day arithmetic", "FAIL", f"{e}")

print("\nSUMMARY:", Counter(s for _, s, _ in results), flush=True)
fails = [(a, d) for a, s, d in results if s == "FAIL"]
for a, d in fails:
    print(f"  FAIL {a}: {d}", flush=True)
