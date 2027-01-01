"""Generate sample JSON Lines for 10 topics and seed the prototype catalogue."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fact_catalogue.config import DB_PATH, DEFAULT_MODEL, DOCS_DIR, LUMEN_REF
from fact_catalogue.pipeline import run_pipeline
from fact_catalogue.store import CatalogueStore

TOPICS = [
    "octopus", "volcanoes", "the moon", "Mercury", "godzilla",
    "cow", "honeybees", "wombats", "penguins", "a tornado",
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--topics", nargs="*", default=TOPICS)
    args = ap.parse_args()

    store = CatalogueStore(args.db)
    out_path = DOCS_DIR / "samples.jsonl"
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    lines: list[dict[str, Any]] = []
    for topic in args.topics:
        r = run_pipeline(topic, store=store, model=args.model, use_llm=True, dedupe=True, store_facts=True)
        print(f"{topic:14s} kept={len(r['kept']):2d} rejected={len(r['rejected']):2d} "
              f"evidence={r['evidence']['title']} rev={r['evidence']['revision']} "
              f"shadow=${r['cost']['total_shadow_usd']:.6f} t={r['timing_ms']['total']:.0f}ms", flush=True)
        for c in r["kept"] + r["rejected"]:
            row = {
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
            }
            lines.append(row)
        # Register alternate surface forms so fetch handles plurals/synonyms/typos.
        aliases = [
            {"alias": t, "canonical_topic": r["canonical_topic"], "qid": r["qid"], "sense": r["sense"]}
            for t in [topic, topic.lower(), r["canonical_topic"]]
        ]
        store.register_aliases(aliases)
    with out_path.open("w", encoding="utf-8") as fh:
        for row in lines:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"Wrote {len(lines)} candidate lines to {out_path}", flush=True)
    print("Catalogue stats:", json.dumps(store.stats()), flush=True)


if __name__ == "__main__":
    main()
