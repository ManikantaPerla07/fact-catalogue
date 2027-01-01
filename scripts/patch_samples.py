"""Append penguins + tornado candidates (evidence search fallback) to samples.jsonl.

These two topics produced zero candidate lines in the first sample run (one had no
resolvable Wikipedia title, the other an empty LLM response). The pipeline now falls
back to MediaWiki search, so both should yield candidates (kept or rejected).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fact_catalogue.config import DB_PATH, DEFAULT_MODEL, DOCS_DIR, LUMEN_REF
from fact_catalogue.pipeline import run_pipeline
from fact_catalogue.store import CatalogueStore

TOPICS = ["penguins", "a tornado"]


def main() -> None:
    store = CatalogueStore(str(DB_PATH))
    path = DOCS_DIR / "samples.jsonl"
    existing = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    existing = [r for r in existing if r["topic"] not in TOPICS]
    lines = list(existing)
    for topic in TOPICS:
        r = run_pipeline(topic, store=store, model=DEFAULT_MODEL, use_llm=True, dedupe=True, store_facts=True)
        print(f"{topic:14s} kept={len(r['kept']):2d} rejected={len(r['rejected']):2d} "
              f"evidence={r['evidence']['title']} rev={r['evidence']['revision']} "
              f"shadow=${r['cost']['total_shadow_usd']:.6f}", flush=True)
        for c in r["kept"] + r["rejected"]:
            lines.append({
                "lumenRef": LUMEN_REF,
                "topic": topic,
                "canonical_topic": r["canonical_topic"],
                "senses": r["senses"],
                "ambiguous": r["ambiguous"],
                "evidence_pack": {
                    "title": r["evidence"]["title"], "url": r["evidence"]["url"],
                    "revision": r["evidence"]["revision"], "timestamp": r["evidence"]["timestamp"],
                },
                **c,
                "generation_timing_ms": r["timing_ms"],
                "generation_cost": r["cost"],
            })
        aliases = [
            {"alias": t, "canonical_topic": r["canonical_topic"], "qid": r["qid"], "sense": r["sense"]}
            for t in [topic, topic.lower(), r["canonical_topic"]]
        ]
        store.register_aliases(aliases)
    with path.open("w", encoding="utf-8") as fh:
        for row in lines:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"Wrote {len(lines)} lines to {path}", flush=True)
    print("Catalogue stats:", json.dumps(store.stats()), flush=True)
    store.close()


if __name__ == "__main__":
    main()
