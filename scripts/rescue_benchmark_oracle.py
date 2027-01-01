"""Re-judge the saved benchmark candidate pool with the cross-model oracle.

The 30 pipeline runs in docs/benchmark.json are valid and expensive; only the
oracle pass failed. Root cause confirmed 2026-12-31: the OpenCode free gateway
returns `provider.free-limit` (429, retryAfter ~1h) once the rolling free quota
is exhausted, account-wide across all free models. Concurrent batches of 20 hit
it wholesale (0/212); sequential batches of 8 got part-way before the cap.

This script reloads the saved runs, judges only candidates with no verdict yet
(resume-safe, persists after every topic-pass), in sequential batches of 5 with
a retry, alternating passes between the primary oracle
(opencode/muse-ember-1.1-free) and the fallback
(opencode/deepseek-v4.1-flash-free), sleeping between passes while the quota
recovers. No pipeline rerun, no human labels.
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
from fact_catalogue.eval import cost_breakdown, latency_stats, oracle_judge, precision_recall
from fact_catalogue.evidence import collect_evidence

PRIMARY = "opencode/muse-ember-1.1-free"
FALLBACK = "opencode/deepseek-v4.1-flash-free"
PATH = DOCS_DIR / "benchmark.json"
MAX_PASSES = 16
PASS_SLEEP_S = 240


def persist(bench: dict, verdicts_by_topic: dict) -> None:
    bench["oracle_verdicts"] = verdicts_by_topic
    PATH.write_text(json.dumps(bench, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> None:
    bench = json.loads(PATH.read_text(encoding="utf-8"))
    runs = bench["runs"]
    models = bench["models"]
    topics = bench["topics"]

    pool_by_topic: dict[str, list[str]] = {}
    evidence_title: dict[str, str] = {}
    for r in runs:
        pool_by_topic.setdefault(r["topic"], [])
        evidence_title.setdefault(r["topic"], (r.get("evidence") or {}).get("title", ""))
        for c in r["kept"] + r["rejected"]:
            if c["text"] not in pool_by_topic[r["topic"]]:
                pool_by_topic[r["topic"]].append(c["text"])
    total = sum(len(v) for v in pool_by_topic.values())

    verdicts_by_topic: dict[str, dict[str, dict[str, str]]] = {
        t: v for t, v in (bench.get("oracle_verdicts") or {}).items() if v
    }
    models_used: set[str] = set()
    packs = {t: collect_evidence(t, evidence_title.get(t, "")) for t in topics}

    for pass_no in range(MAX_PASSES):
        judged = sum(len(verdicts_by_topic.get(t, {})) for t in topics)
        print(f"PASS {pass_no}: judged {judged}/{total}", flush=True)
        if judged >= total:
            break
        oracle = PRIMARY if pass_no % 2 == 0 else FALLBACK
        for topic in topics:
            done = verdicts_by_topic.setdefault(topic, {})
            missing = [t for t in pool_by_topic[topic] if normalize_fact(t) not in done]
            if not missing:
                continue
            got = oracle_judge(missing, packs[topic], model=oracle, batch_size=5, retries=1)
            if got:
                models_used.add(oracle)
                done.update(got)
            print(f"  pass{pass_no} oracle {topic}: {len(done)}/{len(pool_by_topic[topic])} judged (via {oracle})", flush=True)
            persist(bench, verdicts_by_topic)
        judged = sum(len(verdicts_by_topic.get(t, {})) for t in topics)
        if judged >= total:
            break
        print(f"  sleeping {PASS_SLEEP_S}s for free-quota recovery...", flush=True)
        time.sleep(PASS_SLEEP_S)

    judged = sum(len(verdicts_by_topic.get(t, {})) for t in topics)
    print(f"FINAL coverage {judged}/{total}", flush=True)

    per_model = []
    for model in models:
        mruns = [r for r in runs if r["model"] == model]
        prs = []
        for r in mruns:
            prs.append(precision_recall(
                [c["text"] for c in r["kept"]],
                [c["text"] for c in r["kept"] + r["rejected"]],
                verdicts_by_topic.get(r["topic"], {}),
            ))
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
            "model": model,
            "topics_run": len(mruns),
            "kept_total": kept_total,
            "mean_kept_per_topic": round(kept_total / max(1, len(mruns)), 2),
            "precision_true_safe": round(sum(prec) / len(prec), 4) if prec else None,
            "recall_vs_pool_true_safe": round(sum(rec) / len(rec), 4) if rec else None,
            "verified_by_llm_runs": sum(1 for r in mruns if r.get("verified_by_llm")),
            "check_failure_counts": dict(reasons.most_common(12)),
            "cost": cost,
            "latency_ms": latency_stats([r.get("timing_ms", {}).get("total", 0) for r in mruns]),
            "per_topic_pr": prs,
            "per_topic": [
                {"topic": r["topic"], "kept": len(r["kept"]), "rejected": len(r["rejected"]),
                 "timing_ms": r.get("timing_ms", {}), "error": r.get("error", "")}
                for r in mruns
            ],
        })
    per_model.sort(key=lambda x: (-(x["precision_true_safe"] or 0), -x["mean_kept_per_topic"]))

    overall_prs = []
    for topic, pool in pool_by_topic.items():
        kept = [c["text"] for r in runs if r["topic"] == topic for c in r["kept"]]
        p = precision_recall(kept, pool, verdicts_by_topic.get(topic, {}))
        p["topic"] = topic
        p["oracle_judged"] = len(verdicts_by_topic.get(topic, {}))
        p["oracle_total"] = len(pool)
        overall_prs.append(p)
    tp = sum(p["true_positives"] for p in overall_prs)
    fp = sum(p["false_positives"] for p in overall_prs)
    fn = sum(p["false_negatives"] for p in overall_prs)
    overall = {
        "precision_true_safe": round(tp / (tp + fp), 4) if (tp + fp) else None,
        "recall_vs_generated_pool": round(tp / (tp + fn), 4) if (tp + fn) else None,
        "true_positives": tp, "false_positives": fp, "false_negatives": fn,
        "oracle_candidates_judged": judged,
        "oracle_candidates_total": total,
        "method": (
            "Independent cross-model oracle judges the union of all generated candidates on true+safe "
            "against revision-pinned Wikipedia evidence; no human labels. Primary oracle "
            "opencode/muse-ember-1.1-free, fallback opencode/deepseek-v4.1-flash-free (see "
            "oracle_models_used), sequential batches of 5 with one retry and sleep-paced passes. "
            "First passes failed wholesale on the gateway free-usage limit (429 provider.free-limit, "
            "account-wide, ~1h retry window); unjudged candidates count as not-good, which depresses "
            "recall conservatively. Same-model judgement applies only to rows matching an oracle used."
        ),
        "oracle_models_used": sorted(models_used) or [PRIMARY, FALLBACK],
        "per_topic": overall_prs,
    }
    bench.update({
        "oracle_model": PRIMARY,
        "per_model": per_model,
        "overall": overall,
        "oracle_verdicts": verdicts_by_topic,
        "oracle_rescued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "cost_all_models": cost_breakdown(runs),
    })
    PATH.write_text(json.dumps(bench, ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE", json.dumps({
        "overall": overall,
        "ranked": [
            {"model": m["model"], "precision": m["precision_true_safe"],
             "recall": m["recall_vs_pool_true_safe"], "kept_per_topic": m["mean_kept_per_topic"],
             "shadow_per_1k": m["cost"]["shadow_usd_per_1000_kept"],
             "p50_ms": m["latency_ms"].get("p50"), "llm_verified_runs": m["verified_by_llm_runs"]}
            for m in per_model
        ],
    }, indent=2), flush=True)


if __name__ == "__main__":
    main()
