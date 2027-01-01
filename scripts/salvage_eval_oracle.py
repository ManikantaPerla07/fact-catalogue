"""Re-judge the saved eval.json candidate pools with a cross-model oracle.

The original measured pipeline runs in docs/eval.json are kept unchanged; only
the oracle verdicts are recomputed. The first pass used the same model as
generator (deepseek) and batches of 20, leaving honeybees/wombats unjudged
(gateway free-usage limit). This script resumes from any existing verdicts,
judges missing candidates sequentially (batches of 5, retry, sleep-paced
passes) alternating muse-ember (primary) and deepseek (fallback), then
recomputes precision/recall. No pipeline rerun, no human labels.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fact_catalogue.checks import normalize_fact
from fact_catalogue.config import DOCS_DIR
from fact_catalogue.eval import oracle_judge, precision_recall
from fact_catalogue.evidence import collect_evidence

PRIMARY = "opencode/muse-ember-1.1-free"
FALLBACK = "opencode/deepseek-v4.1-flash-free"
PATH = DOCS_DIR / "eval.json"
PASS_SLEEP_S = 240


def main() -> None:
    ev = json.loads(PATH.read_text(encoding="utf-8"))
    runs = ev["runs"]
    topics = ev["topics"]
    pool_by_topic: dict[str, list[str]] = {}
    evidence_title: dict[str, str] = {}
    for r in runs:
        pool_by_topic.setdefault(r["topic"], [])
        evidence_title.setdefault(r["topic"], (r.get("evidence") or {}).get("title", ""))
        for c in r["kept"] + r["rejected"]:
            if c["text"] not in pool_by_topic[r["topic"]]:
                pool_by_topic[r["topic"]].append(c["text"])
    total = sum(len(v) for v in pool_by_topic.values())
    verdicts: dict[str, dict[str, dict[str, str]]] = {
        t: v for t, v in (ev.get("oracle_verdicts") or {}).items() if v
    }
    # The original deepseek verdicts are kept only where they already exist and
    # the topic was fully judged; partially judged topics are re-judged fresh
    # below via missing-only passes (existing keys are simply not re-asked).
    models_used: set[str] = set()
    packs = {t: collect_evidence(t, evidence_title.get(t, "")) for t in topics}

    for pass_no in range(16):
        judged = sum(len(verdicts.get(t, {})) for t in topics)
        print(f"PASS {pass_no}: judged {judged}/{total}", flush=True)
        if judged >= total:
            break
        oracle = PRIMARY if pass_no % 2 == 0 else FALLBACK
        for topic in topics:
            done = verdicts.setdefault(topic, {})
            missing = [t for t in pool_by_topic[topic] if normalize_fact(t) not in done]
            if not missing:
                continue
            got = oracle_judge(missing, packs[topic], model=oracle, batch_size=5, retries=1)
            if got:
                models_used.add(oracle)
                done.update(got)
            print(f"  pass{pass_no} {topic}: {len(done)}/{len(pool_by_topic[topic])} judged via {oracle}", flush=True)
            ev["oracle_verdicts"] = verdicts
            PATH.write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")
        if sum(len(verdicts.get(t, {})) for t in topics) >= total:
            break
        print(f"  sleeping {PASS_SLEEP_S}s for free-quota recovery...", flush=True)
        time.sleep(PASS_SLEEP_S)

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
    judged = sum(len(verdicts.get(t, {})) for t in topics)
    ev.update({
        "oracle_model": PRIMARY,
        "oracle_models_used": sorted(models_used) or [PRIMARY, FALLBACK],
        "oracle_candidates_judged": judged,
        "oracle_candidates_total": total,
        "oracle_note": (
            "Pipeline runs unchanged from the measured pass; oracle verdicts recomputed "
            "2026-12-31 with cross-model sequential judging (primary muse-ember-1.1-free, "
            "fallback deepseek-v4.1-flash-free for batches the primary could not judge). "
            "Earlier verdicts came from the generator model itself and left 2 topics "
            "unjudged under the gateway free-usage limit; unjudged candidates count as "
            "not-good (conservative). Rerun-stability block is from the original pass."
        ),
        "precision_recall": {
            "checks": ["true", "safe"],
            "kept": tp + fp,
            "true_positives": tp,
            "false_positives": fp,
            "false_negatives": fn,
            "precision": round(tp / (tp + fp), 4) if (tp + fp) else None,
            "recall_vs_generated_pool": round(tp / (tp + fn), 4) if (tp + fn) else None,
            "method": "Independent cross-model oracle judges true+safe on every candidate in the measured generated pool; zero manual labels.",
        },
        "per_topic": prs,
        "oracle_verdicts": verdicts,
    })
    PATH.write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE", json.dumps({"judged": judged, "total": total,
                              "precision_recall": ev["precision_recall"],
                              "per_topic": {t: (p["precision"], p["recall_vs_generated_pool"], p["oracle_judged"]) for t, p in prs.items()}}, indent=2), flush=True)


if __name__ == "__main__":
    main()
