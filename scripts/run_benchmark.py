"""Part 3: benchmark every available model on the same pipeline and topics."""

from __future__ import annotations

import concurrent.futures
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fact_catalogue.config import DOCS_DIR, SHADOW_PRICES
from fact_catalogue.eval import cost_breakdown, latency_stats, oracle_judge, precision_recall, rerun_stability
from fact_catalogue.evidence import collect_evidence
from fact_catalogue.pipeline import run_pipeline
from fact_catalogue.store import CatalogueStore

TOPICS = ["octopus", "Mercury", "cow"]
ORACLE_MODEL = "opencode/muse-ember-1.1-free"
WORKERS = 3
MODEL_TIMEOUT = 90.0


def one_run(args: tuple[str, str]) -> dict[str, Any]:
    model, topic = args
    store = CatalogueStore(":memory:")
    try:
        r = run_pipeline(model=model, topic=topic, store=store, use_llm=True,
                         dedupe=False, store_facts=False, model_timeout=MODEL_TIMEOUT)
        r["model"] = model
        return r
    except Exception as exc:  # noqa: BLE001
        return {"model": model, "topic": topic, "error": f"{type(exc).__name__}:{exc}",
                "kept": [], "rejected": [], "cost": {}, "timing_ms": {}}


def main() -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    models = list(SHADOW_PRICES.keys())
    jobs = [(m, t) for m in models for t in TOPICS]
    print(f"Benchmarking {len(models)} models x {len(TOPICS)} topics = {len(jobs)} pipeline runs", flush=True)
    t0 = time.time()
    runs: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(one_run, job): job for job in jobs}
        for fut in concurrent.futures.as_completed(futs):
            r = fut.result()
            runs.append(r)
            print(f"  {r['model'].split('/')[-1]:32s} {r['topic']:12s} kept={len(r['kept']):2d} "
                  f"rej={len(r['rejected']):2d} llm_verify={r.get('verified_by_llm')} "
                  f"t={r.get('timing_ms',{}).get('total',0):.0f}ms", flush=True)
    print(f"Pipeline runs done in {time.time()-t0:.1f}s", flush=True)

    # Independent automated oracle over the union of all candidates (no human labels).
    pool_by_topic: dict[str, list[str]] = {}
    for r in runs:
        pool_by_topic.setdefault(r["topic"], [])
        for c in r["kept"] + r["rejected"]:
            if c["text"] not in pool_by_topic[r["topic"]]:
                pool_by_topic[r["topic"]].append(c["text"])
    print(f"Oracle judging {sum(len(v) for v in pool_by_topic.values())} unique candidates "
          f"across {len(pool_by_topic)} topics with {ORACLE_MODEL}", flush=True)
    verdicts_by_topic: dict[str, dict[str, dict[str, str]]] = {}
    # Sequential small-batch judging: 3 concurrent judges with batches of 20 timed
    # out wholesale on the free gateway (0/212 judged) in the first pass.
    for topic in pool_by_topic:
        pack = collect_evidence(topic, "Octopus" if topic == "octopus" else "")
        verdicts = oracle_judge(pool_by_topic[topic], pack, model=ORACLE_MODEL, batch_size=8)
        verdicts_by_topic[topic] = verdicts
        print(f"  oracle {topic}: {len(verdicts)}/{len(pool_by_topic[topic])} judged", flush=True)

    # Per-model results
    per_model: list[dict[str, Any]] = []
    for model in models:
        mruns = [r for r in runs if r["model"] == model]
        prs = []
        for r in mruns:
            v = verdicts_by_topic.get(r["topic"], {})
            prs.append(precision_recall(
                [c["text"] for c in r["kept"]],
                [c["text"] for c in r["kept"] + r["rejected"]],
                v,
            ))
        reasons = Counter()
        for r in mruns:
            for c in r["rejected"]:
                for f in c.get("failed_checks", []):
                    reasons[f] += 1
        cost = cost_breakdown(mruns)
        lats = [r.get("timing_ms", {}).get("total", 0) for r in mruns]
        kept_total = sum(len(r["kept"]) for r in mruns)
        prec = [p["precision"] for p in prs if p["precision"] is not None]
        rec = [p["recall_vs_generated_pool"] for p in prs if p["recall_vs_generated_pool"] is not None]
        per_model.append({
            "model": model,
            "topics_run": len(mruns),
            "kept_total": kept_total,
            "mean_kept_per_topic": round(kept_total / max(1, len(mruns)), 2),
            "precision_true_safe": round(sum(prec) / len(prec), 4) if prec else None,
            "recall_vs_pool_true_safe": round(sum(rec) / len(rec), 4) if rec else None,
            "verified_by_llm_runs": sum(1 for r in mruns if r.get("verified_by_llm")),
            "check_failure_counts": dict(reasons.most_common(12)),
            "cost": cost,
            "latency_ms": latency_stats(lats),
            "per_topic": [
                {"topic": r["topic"], "kept": len(r["kept"]), "rejected": len(r["rejected"]),
                 "timing_ms": r.get("timing_ms", {}), "error": r.get("error", "")}
                for r in mruns
            ],
        })
    per_model.sort(key=lambda x: (-(x["precision_true_safe"] or 0), -x["mean_kept_per_topic"]))

    # Overall pipeline precision/recall across all models (pool = all candidates).
    overall_prs = []
    for topic, pool in pool_by_topic.items():
        kept = [c["text"] for r in runs if r["topic"] == topic for c in r["kept"]]
        overall_prs.append(precision_recall(kept, pool, verdicts_by_topic.get(topic, {})))
    tp = sum(p["true_positives"] for p in overall_prs)
    fp = sum(p["false_positives"] for p in overall_prs)
    fn = sum(p["false_negatives"] for p in overall_prs)
    overall = {
        "precision_true_safe": round(tp / (tp + fp), 4) if (tp + fp) else None,
        "recall_vs_generated_pool": round(tp / (tp + fn), 4) if (tp + fn) else None,
        "true_positives": tp, "false_positives": fp, "false_negatives": fn,
        "oracle_candidates_judged": sum(len(v) for v in verdicts_by_topic.values()),
        "method": "Independent cross-model oracle judges the union of all generated candidates on true+safe; no human labels. Oracle model is listed in oracle_model and differs from 9 of the 10 benchmarked models (same-model judgement applies only to that one row).",
        "per_topic": {p["checks"][0]: {} for p in overall_prs},
    }
    result = {
        "models": models,
        "topics": TOPICS,
        "oracle_model": ORACLE_MODEL,
        "workers": WORKERS,
        "elapsed_s": round(time.time() - t0, 1),
        "per_model": per_model,
        "overall": overall,
        "cost_all_models": cost_breakdown(runs),
        "runs": runs,
        "oracle_verdicts": verdicts_by_topic,
    }
    (DOCS_DIR / "benchmark.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE", json.dumps({"overall": overall, "top3": [
        {"model": m["model"], "precision": m["precision_true_safe"], "kept": m["mean_kept_per_topic"],
         "shadow_per_1k": m["cost"]["shadow_usd_per_1000_kept"], "p50_ms": m["latency_ms"].get("p50")}
        for m in per_model[:3]
    ]}, indent=2), flush=True)


if __name__ == "__main__":
    main()
