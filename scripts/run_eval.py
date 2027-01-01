"""Measured evaluation: precision/recall via independent oracle, cost, rerun stability."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fact_catalogue.config import DEFAULT_MODEL, DOCS_DIR
from fact_catalogue.eval import cost_breakdown, oracle_judge, precision_recall, rerun_stability
from fact_catalogue.evidence import collect_evidence
from fact_catalogue.pipeline import run_pipeline
from fact_catalogue.store import CatalogueStore

EVAL_TOPICS = ["octopus", "volcanoes", "the moon", "Mercury", "godzilla", "cow", "wombats", "honeybees", "penguins", "a tornado"]
ORACLE = "opencode/crux-alpha-free"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--oracle", default=ORACLE)
    ap.add_argument("--topics", nargs="*", default=EVAL_TOPICS)
    args = ap.parse_args()

    runs = []
    for topic in args.topics:
        store = CatalogueStore(":memory:")
        r = run_pipeline(topic=topic, store=store, model=args.model, use_llm=True,
                         dedupe=False, store_facts=False)
        runs.append(r)
        print(f"EVAL {topic:14s} kept={len(r['kept']):2d} rej={len(r['rejected']):2d} "
              f"llm_verify={r['verified_by_llm']} t={r['timing_ms']['total']:.0f}ms", flush=True)

    verdicts = {}
    for topic in args.topics:
        pool = []
        for r in runs:
            if r["topic"] == topic:
                for c in r["kept"] + r["rejected"]:
                    if c["text"] not in pool:
                        pool.append(c["text"])
        pack = collect_evidence(topic)
        v = oracle_judge(pool, pack, model=args.oracle)
        verdicts[topic] = v
        print(f"ORACLE {topic:14s} judged {len(v)}/{len(pool)}", flush=True)

    prs = {}
    for topic in args.topics:
        r = next(x for x in runs if x["topic"] == topic)
        pool = [c["text"] for c in r["kept"] + r["rejected"]]
        prs[topic] = precision_recall([c["text"] for c in r["kept"]], pool, verdicts[topic])
    tp = sum(p["true_positives"] for p in prs.values())
    fp = sum(p["false_positives"] for p in prs.values())
    fn = sum(p["false_negatives"] for p in prs.values())

    # Rerun stability on the same topic, dedupe disabled so candidate sets are comparable.
    st = CatalogueStore(":memory:")
    a = run_pipeline("octopus", store=st, model=args.model, use_llm=True, dedupe=False, store_facts=False)
    b = run_pipeline("octopus", store=st, model=args.model, use_llm=True, dedupe=False, store_facts=False)
    stability = rerun_stability(a, b)
    # Also verify that a rerun WITH dedupe into a persistent store adds no duplicate facts.
    st2 = CatalogueStore(":memory:")
    run_pipeline("octopus", store=st2, model=args.model, use_llm=True, dedupe=True, store_facts=True)
    before = st2.stats()["active_facts"]
    run_pipeline("octopus", store=st2, model=args.model, use_llm=True, dedupe=True, store_facts=True)
    stability["rerun_with_dedupe_new_facts"] = st2.stats()["active_facts"] - before

    failures = Counter()
    for r in runs:
        for c in r["rejected"]:
            for f in c.get("failed_checks", []):
                failures[f] += 1

    result = {
        "model": args.model,
        "oracle_model": args.oracle,
        "topics": args.topics,
        "precision_recall": {
            "checks": ["true", "safe"],
            "kept": tp + fp,
            "true_positives": tp,
            "false_positives": fp,
            "false_negatives": fn,
            "precision": round(tp / (tp + fp), 4) if (tp + fp) else None,
            "recall_vs_generated_pool": round(tp / (tp + fn), 4) if (tp + fn) else None,
            "method": "Independent oracle model judges true+safe on every candidate in the measured generated pool; zero manual labels.",
        },
        "per_topic": prs,
        "cost": cost_breakdown(runs),
        "rerun_stability": stability,
        "rejection_reasons": dict(failures.most_common()),
        "runs": runs,
        "oracle_verdicts": verdicts,
        "lumenRef": "K7-heron",
    }
    out = DOCS_DIR / "eval.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print("EVAL RESULT:", json.dumps({
        "precision": result["precision_recall"]["precision"],
        "recall": result["precision_recall"]["recall_vs_generated_pool"],
        "cost_per_1k_shadow": result["cost"]["shadow_usd_per_1000_kept"],
        "cost_per_1k_actual": result["cost"]["actual_usd_per_1000_kept"],
        "cost_split": [result["cost"]["generation_share_pct"], result["cost"]["verification_share_pct"]],
        "stability": stability,
    }, indent=2), flush=True)


if __name__ == "__main__":
    main()
