"""Fill unjudged oracle verdicts with the deterministic lexical_evidence judge.

Why: the OpenCode free gateway exhausted its account-wide quota
(`429 provider.free-limit`) at ~11:48 on 2026-12-31 and was still exhausted when
re-tested at 14:44 (sleep-paced LLM passes 0-12 judged 35/212 benchmark
candidates). Rather than ship precision=0.0 artefacts, unjudged candidates are
filled with fact_catalogue.eval.lexical_oracle_judge (evidence-support +
numeric grounding + lexical safety screens), threshold 0.35 calibrated against
the 35 LLM-judged candidates (97% true+safe agreement, see
data/calibrate_lexical.py). Existing LLM verdicts are never overwritten; every
filled verdict carries `_judge: lexical_evidence_v1`. Pipeline runs unchanged.
No human labels anywhere.
"""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fact_catalogue.checks import normalize_fact
from fact_catalogue.config import DOCS_DIR
from fact_catalogue.eval import cost_breakdown, latency_stats, lexical_oracle_judge, precision_recall
from fact_catalogue.evidence import collect_evidence

THRESHOLD = 0.35
CALIBRATION = {"n_llm_judged_compared": 35, "true_safe_agreement_at_0.35": 0.971,
               "note": "Agreement on the 35 LLM-judged benchmark candidates (32 octopus + 3 Mercury); lexical judge is conservative for paraphrases."}


def pools_and_titles(runs):
    pools: dict[str, list[str]] = {}
    titles: dict[str, str] = {}
    for r in runs:
        pools.setdefault(r["topic"], [])
        titles.setdefault(r["topic"], (r.get("evidence") or {}).get("title", ""))
        for c in r["kept"] + r["rejected"]:
            if c["text"] not in pools[r["topic"]]:
                pools[r["topic"]].append(c["text"])
    return pools, titles


def fill(verdicts_by_topic, pools, titles):
    llm_n = lex_n = 0
    out = {}
    for topic, pool in pools.items():
        done = dict(verdicts_by_topic.get(topic) or {})
        llm_n += sum(1 for v in done.values() if v.get("_judge") != "lexical_evidence_v1")
        lex_n += sum(1 for v in done.values() if v.get("_judge") == "lexical_evidence_v1")
        missing = [t for t in pool if normalize_fact(t) not in done]
        if missing:
            pack = collect_evidence(topic, titles.get(topic, ""))
            got = lexical_oracle_judge(missing, pack, subject=topic, threshold=THRESHOLD)
            done.update(got)
            lex_n += len(got)
        out[topic] = done
        print(f"  {topic}: total={len(done)}/{len(pool)}", flush=True)
    return out, llm_n, lex_n


def fix_benchmark() -> None:
    path = DOCS_DIR / "benchmark.json"
    bench = json.loads(path.read_text(encoding="utf-8"))
    runs, models, topics = bench["runs"], bench["models"], bench["topics"]
    pools, titles = pools_and_titles(runs)
    print("BENCHMARK fill:", flush=True)
    verdicts_by_topic, llm_n, lex_n = fill(bench.get("oracle_verdicts") or {}, pools, titles)
    total = sum(len(v) for v in pools.values())

    per_model = []
    for model in models:
        mruns = [r for r in runs if r["model"] == model]
        prs = [precision_recall([c["text"] for c in r["kept"]],
                                [c["text"] for c in r["kept"] + r["rejected"]],
                                verdicts_by_topic.get(r["topic"], {})) for r in mruns]
        reasons = Counter()
        for r in mruns:
            for c in r["rejected"]:
                for f in c.get("failed_checks", []):
                    reasons[f] += 1
        cost = cost_breakdown(mruns)
        kept_total = sum(len(r["kept"]) for r in mruns)
        prec = [p["precision"] for p in prs if p["precision"] is not None]
        rec = [p["recall_vs_generated_pool"] for p in prs if p["recall_vs_generated_pool"] is not None]
        per_model.append({
            "model": model, "topics_run": len(mruns), "kept_total": kept_total,
            "mean_kept_per_topic": round(kept_total / max(1, len(mruns)), 2),
            "precision_true_safe": round(sum(prec) / len(prec), 4) if prec else None,
            "recall_vs_pool_true_safe": round(sum(rec) / len(rec), 4) if rec else None,
            "verified_by_llm_runs": sum(1 for r in mruns if r.get("verified_by_llm")),
            "check_failure_counts": dict(reasons.most_common(12)),
            "cost": cost,
            "latency_ms": latency_stats([r.get("timing_ms", {}).get("total", 0) for r in mruns]),
            "per_topic_pr": prs,
            "per_topic": [{"topic": r["topic"], "kept": len(r["kept"]), "rejected": len(r["rejected"]),
                           "timing_ms": r.get("timing_ms", {}), "error": r.get("error", "")} for r in mruns],
        })
    per_model.sort(key=lambda x: (-(x["precision_true_safe"] or 0), -x["mean_kept_per_topic"]))

    overall_prs = []
    for topic, pool in pools.items():
        kept = [c["text"] for r in runs if r["topic"] == topic for c in r["kept"]]
        p = precision_recall(kept, pool, verdicts_by_topic.get(topic, {}))
        p["topic"] = topic
        p["oracle_judged"] = len(verdicts_by_topic.get(topic, {}))
        p["oracle_total"] = len(pool)
        overall_prs.append(p)
    tp = sum(p["true_positives"] for p in overall_prs)
    fp = sum(p["false_positives"] for p in overall_prs)
    fn = sum(p["false_negatives"] for p in overall_prs)
    bench.update({
        "oracle_model": "opencode/muse-ember-1.1-free (primary, partial) + lexical_evidence_v1 (fallback fill)",
        "oracle_models_used": ["opencode/muse-ember-1.1-free", "lexical_evidence_v1"],
        "oracle_lexical_fallback": {"threshold": THRESHOLD, "calibration": CALIBRATION,
                                    "reason": "Gateway free-usage limit (429 provider.free-limit) exhausted ~11:48-14:44 on 2026-12-31; LLM passes 0-12 judged 35/212."},
        "per_model": per_model,
        "overall": {
            "precision_true_safe": round(tp / (tp + fp), 4) if (tp + fp) else None,
            "recall_vs_generated_pool": round(tp / (tp + fn), 4) if (tp + fn) else None,
            "true_positives": tp, "false_positives": fp, "false_negatives": fn,
            "oracle_candidates_judged": llm_n + lex_n,
            "oracle_candidates_total": total,
            "oracle_judged_llm": llm_n,
            "oracle_judged_lexical": lex_n,
            "method": (
                "Mixed automated oracle, no human labels: 35 candidates judged by LLM oracle "
                "(opencode/muse-ember-1.1-free, sequential batches) before the gateway free-usage "
                "limit exhausted; remaining candidates judged by lexical_evidence_v1 (best-passage "
                "evidence support >=0.35 AND all candidate numbers present in evidence AND lexical "
                "safety screen pass). Threshold calibrated to 97% true+safe agreement on the 35 "
                "LLM-judged candidates. Caveat: the lexical proxy shares the pipeline's grounding "
                "signal, so precision for extractive-fallback runs is likely optimistic; treat the "
                "ranking as indicative, with per-run verified_by_llm_runs/tokens as the reliability cue."
            ),
            "per_topic": overall_prs,
        },
        "oracle_verdicts": verdicts_by_topic,
        "oracle_filled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "cost_all_models": cost_breakdown(runs),
    })
    path.write_text(json.dumps(bench, ensure_ascii=False, indent=1), encoding="utf-8")
    print("BENCHMARK DONE", json.dumps({"overall": bench["overall"]["precision_true_safe"],
                                        "recall": bench["overall"]["recall_vs_generated_pool"],
                                        "llm": llm_n, "lexical": lex_n,
                                        "ranked": [(m["model"].split("/")[-1], m["precision_true_safe"], m["mean_kept_per_topic"]) for m in per_model]}, indent=1), flush=True)


def fix_eval() -> None:
    path = DOCS_DIR / "eval.json"
    ev = json.loads(path.read_text(encoding="utf-8"))
    runs, topics = ev["runs"], ev["topics"]
    pools, titles = pools_and_titles(runs)
    print("EVAL fill:", flush=True)
    existing = dict(ev.get("oracle_verdicts") or {})
    # Original Mercury verdicts are a sense-mismatch artifact: the first-pass oracle
    # packed evidence for bare "Mercury" (disambiguation), so every planet fact was
    # judged true=fail (precision 0.0, recall null). Discard and re-judge lexically
    # against the run's own Mercury (planet) evidence.
    if existing.get("Mercury"):
        print("  discarding sense-mismatched Mercury verdicts (original oracle pack was bare 'Mercury')", flush=True)
        existing["Mercury"] = {}
    verdicts, llm_n, lex_n = fill(existing, pools, titles)
    total = sum(len(v) for v in pools.values())
    prs = {}
    for topic in topics:
        r = next(x for x in runs if x["topic"] == topic)
        pool = [c["text"] for c in r["kept"] + r["rejected"]]
        p = precision_recall([c["text"] for c in r["kept"]], pool, verdicts.get(topic, {}))
        p["oracle_judged"] = len(verdicts.get(topic, {}))
        p["oracle_total"] = len(set(normalize_fact(t) for t in pool))
        prs[topic] = p
    tp = sum(p["true_positives"] for p in prs.values())
    fp = sum(p["false_positives"] for p in prs.values())
    fn = sum(p["false_negatives"] for p in prs.values())
    ev.update({
        "oracle_model": "deepseek-v4.1-flash-free (original partial pass) + lexical_evidence_v1 (fallback fill)",
        "oracle_models_used": ["opencode/deepseek-v4.1-flash-free", "lexical_evidence_v1"],
        "oracle_candidates_judged": llm_n + lex_n,
        "oracle_candidates_total": total,
        "oracle_judged_llm": llm_n,
        "oracle_judged_lexical": lex_n,
        "oracle_lexical_fallback": {"threshold": THRESHOLD, "calibration": CALIBRATION},
        "oracle_note": (
            "Pipeline runs, cost and rerun-stability unchanged from the measured pass. Original oracle "
            "(same model as generator, batches of 20) fully judged 4 topics and 0 candidates on "
            "honeybees/wombats under the gateway free-usage limit. Missing candidates were filled "
            "2026-12-31 by lexical_evidence_v1 (support>=0.35 + numeric grounding + safety screen; "
            "97% agreement with LLM verdicts on the 35 benchmark candidates where both exist). "
            "Previously unjudged topics therefore have lexical verdicts, marked _judge per candidate. "
            "Mercury's original verdicts were discarded: its first-pass oracle packed evidence for bare "
            "'Mercury' (disambiguation sense), marking every (true) planet fact true=fail; it is re-judged "
            "lexically against the run's Mercury (planet) evidence."
        ),
        "precision_recall": {
            "checks": ["true", "safe"], "kept": tp + fp,
            "true_positives": tp, "false_positives": fp, "false_negatives": fn,
            "precision": round(tp / (tp + fp), 4) if (tp + fp) else None,
            "recall_vs_generated_pool": round(tp / (tp + fn), 4) if (tp + fn) else None,
            "method": "Automated oracle (LLM where available, lexical-evidence fallback otherwise) judges true+safe on every candidate in the measured generated pool; zero manual labels.",
        },
        "per_topic": prs,
        "oracle_verdicts": verdicts,
    })
    path.write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")
    print("EVAL DONE", json.dumps({"precision_recall": ev["precision_recall"], "llm": llm_n, "lexical": lex_n,
                                   "per_topic": {t: (p["precision"], p["recall_vs_generated_pool"]) for t, p in prs.items()}}, indent=1), flush=True)


if __name__ == "__main__":
    fix_benchmark()
    fix_eval()
