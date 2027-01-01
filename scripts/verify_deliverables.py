"""One-command deliverables check: samples, benchmark, eval, load test, PDF, video, live API."""

from __future__ import annotations

import json
import sys
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
ok = True


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}", flush=True)
    ok = ok and cond


rows = [json.loads(l) for l in (DOCS / "samples.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
topics = Counter(r["topic"] for r in rows)
check("samples: 10 topics", len(topics) == 10, f"{dict(topics)} ({len(rows)} lines)")
check("samples: lumenRef K7-heron everywhere", all(r.get("lumenRef") == "K7-heron" for r in rows))
need = {"text", "status", "checks", "failed_checks", "evidence", "cost", "generator", "score", "why_fun"}
check("samples: Part-1 fields on every line", all(need <= set(r) for r in rows),
      f"missing example: {sorted(need - set(rows[0])) if rows else 'no rows'}")
check("samples: kept+rejected present", {"kept", "rejected"} <= {r["status"] for r in rows},
      str(Counter(r["status"] for r in rows)))

bench = json.loads((DOCS / "benchmark.json").read_text(encoding="utf-8"))
ov = bench.get("overall", {})
check("benchmark: 10 models x 3 topics", len(bench.get("per_model", [])) == 10 and len(bench.get("runs", [])) == 30,
      f"runs={len(bench.get('runs', []))}")
check("benchmark: oracle judged pool", ov.get("oracle_candidates_judged", 0) > 0,
      f"judged={ov.get('oracle_candidates_judged')}/{ov.get('oracle_candidates_total')} precision={ov.get('precision_true_safe')} recall={ov.get('recall_vs_generated_pool')}")
check("benchmark: per-model precision present", all(m.get("precision_true_safe") is not None for m in bench.get("per_model", [])),
      ", ".join(f"{m['model'].split('/')[-1]}={m.get('precision_true_safe')}" for m in bench.get("per_model", [])[:4]))

ev = json.loads((DOCS / "eval.json").read_text(encoding="utf-8"))
pr = ev.get("precision_recall", {})
check("eval: precision/recall measured", pr.get("precision") is not None,
      f"P={pr.get('precision')} R={pr.get('recall_vs_generated_pool')} judged={ev.get('oracle_candidates_judged')} cost/1k shadow=${ev.get('cost', {}).get('shadow_usd_per_1000_kept')}")

load = json.loads((DOCS / "load_test.json").read_text(encoding="utf-8"))
srv = load.get("load", {}).get("server_latency_ms", {})
check("load: server p99 < 50ms", (srv.get("p99") or 999) < 50, f"p50={srv.get('p50')} p99={srv.get('p99')} achieved_qps={load.get('load', {}).get('achieved_qps')}")
check("load: tide header on all successful", load.get("load", {}).get("tide_header_ok") == load.get("load", {}).get("statuses", {}).get("200"),
      f"tide_ok={load.get('load', {}).get('tide_header_ok')} http200={load.get('load', {}).get('statuses', {}).get('200')} failed={load.get('load', {}).get('statuses', {}).get('0', 0)}")

pdf = DOCS / "DESIGN_NOTE.pdf"
check("design note exists", pdf.exists(), f"{pdf.stat().st_size if pdf.exists() else 0} bytes")
video = DOCS / "demo.mp4"
check("demo video exists", video.exists() and video.stat().st_size > 100_000, f"{video.stat().st_size if video.exists() else 0} bytes")

try:
    with urllib.request.urlopen(BASE + "/health", timeout=15) as r:
        health = json.loads(r.read())
        check("api: health + tide", r.headers.get("X-Catalogue-Tide") == "ebb", str(health.get("stats")))
    import time as _time
    with urllib.request.urlopen(BASE + f"/v1/fetch?topic=cow&reader_id=verify-{_time.time_ns()}", timeout=15) as r:
        d = json.loads(r.read())
        check("api: fetch cow->Cattle best-first", d["matched_topic"] == "Cattle" and d["count"] > 0,
              f"count={d['count']} first={d['facts'][0]['text'][:60] if d['facts'] else ''}")
except Exception as exc:  # noqa: BLE001
    check("api: reachable", False, f"{type(exc).__name__}: {exc}")

print("ALL OK" if ok else "SOME CHECKS FAILED", flush=True)
sys.exit(0 if ok else 1)
