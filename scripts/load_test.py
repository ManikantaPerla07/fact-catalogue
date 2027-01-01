"""Measured fetch latency under load + functional catalogue checks."""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fact_catalogue.eval import latency_stats
from fact_catalogue.store import CatalogueStore

TOPICS = ["octopus", "volcanoes", "the moon", "Mercury", "godzilla", "cow", "wombats", "honeybees", "penguins", "not_a_real_topic_xyz"]


async def smoke(base: str) -> dict:
    checks: dict[str, object] = {}
    run = str(time.time_ns())[-8:]  # unique readers per run; seen-history persists in the DB
    async with httpx.AsyncClient(base_url=base, timeout=20.0) as c:
        r = await c.get("/v1/fetch", params={"topic": "cow", "reader_id": f"smoke-{run}-1"})
        checks["tide_header"] = r.headers.get("x-catalogue-tide")
        cow = r.json()
        checks["cow_matches_cattle"] = cow["matched_topic"]
        checks["cow_facts"] = [f["text"] for f in cow["facts"]]

        seen_ids = [f["fact_id"] for f in cow["facts"]]
        await asyncio.sleep(1.3)  # write-behind seen-flush (1 s) so any worker sees it
        r2 = await c.get("/v1/fetch", params={"topic": "cows", "reader_id": f"smoke-{run}-1"})
        ids2 = [f["fact_id"] for f in r2.json()["facts"]]
        checks["repeat_reader_no_duplicates"] = not (set(seen_ids) & set(ids2))
        checks["plural_match"] = r2.json()["match_type"]

        r3 = await c.get("/v1/fetch", params={"topic": "octopuss", "reader_id": f"smoke-{run}-2"})
        checks["typo_match"] = r3.json()["match_type"]
        checks["typo_matched_topic"] = r3.json()["matched_topic"]

        rm = await c.get("/v1/fetch", params={"topic": "Mercury", "reader_id": f"smoke-{run}-3"})
        checks["mercury_ambiguous"] = rm.json()["ambiguous"]
        checks["mercury_senses"] = [s["canonical"] for s in rm.json()["senses"]]

        re = await c.get("/v1/fetch", params={"topic": "not_a_real_topic_xyz", "reader_id": f"smoke-{run}-4"})
        checks["empty_topic"] = {"count": re.json()["count"], "latency_ms": re.json()["server_latency_ms"],
                                 "tide": re.headers.get("x-catalogue-tide")}

        rs = await c.get("/v1/fetch", params={"topic": "wombats", "reader_id": f"smoke-{run}-5", "safety": "strict"})
        checks["strict_safety"] = {"count": rs.json()["count"], "tiers": list({f["safety_tier"] for f in rs.json()["facts"]})}

        ra = await c.get("/v1/fetch", params={"topic": "wombats", "reader_id": f"smoke-{run}-6", "age_min": 6, "age_max": 8})
        checks["age_band"] = {"count": ra.json()["count"], "bands": [[f["age_min"], f["age_max"]] for f in ra.json()["facts"]]}

        # Retraction propagation on a throwaway probe fact (never a real catalogue fact).
        probe_id = create_probe_fact()
        if probe_id:
            # Server workers pick up external writes via an mtime check; poll briefly.
            before = None
            for _ in range(20):
                before = await c.get("/v1/fetch", params={"topic": "ProbeTopic", "reader_id": f"smoke-{run}-probe"})
                if any(f["fact_id"] == probe_id for f in before.json()["facts"]):
                    break
                await asyncio.sleep(0.3)
            rr = await c.post("/v1/retract", json={"fact_id": probe_id, "reason": "load_test_check"})
            after = await c.get("/v1/fetch", params={"topic": "ProbeTopic", "reader_id": f"smoke-{run}-probe2"})
            aud = await c.get(f"/v1/audit/{probe_id}")
            checks["retraction"] = {
                "probe_fact_id": probe_id,
                "visible_before": any(f["fact_id"] == probe_id for f in before.json()["facts"]),
                "status": rr.json().get("status"),
                "absent_immediately": all(f["fact_id"] != probe_id for f in after.json()["facts"]),
            }
            checks["audit"] = {"retracted": aud.json().get("retracted"), "has_evidence": bool(aud.json().get("evidence")),
                               "has_checks": bool(aud.json().get("checks")), "has_cost": bool(aud.json().get("cost"))}
            delete_probe_fact(probe_id)
    return checks


def create_probe_fact() -> int | None:
    """Insert one clearly-labelled probe fact directly into the catalogue DB."""
    import os
    db = os.getenv("FACT_DB_PATH", str(Path(__file__).resolve().parent.parent / "data" / "catalogue.sqlite3"))
    store = CatalogueStore(db)
    try:
        res = store.insert_fact({
            "text": "ProbeTopic is a test topic used only to verify retraction works.",
            "canonical_topic": "ProbeTopic", "qid": "Q0PROBE", "sense": "probe",
            "safety_tier": "standard", "score": 0.5,
            "evidence": [{"source": "load_test", "title": "ProbeTopic", "url": "http://127.0.0.1/",
                          "revision": 1, "revision_timestamp": "", "snippet": "probe"}],
            "checks": {"clear": {"check": "clear", "status": "pass", "reason": "", "detail": {}}},
            "cost": {"generation": {"shadow_usd": 0.0}}, "provenance": {"generator": "load_test"},
            "aliases": [{"alias": "probetopic", "canonical_topic": "ProbeTopic", "qid": "Q0PROBE", "sense": "probe"}],
        })
        return int(res["fact_id"]) if res.get("inserted") else None
    finally:
        store.close()


def delete_probe_fact(fact_id: int) -> None:
    import os, sqlite3
    db = os.getenv("FACT_DB_PATH", str(Path(__file__).resolve().parent.parent / "data" / "catalogue.sqlite3"))
    conn = sqlite3.connect(db, timeout=10.0)
    try:
        conn.execute("DELETE FROM facts WHERE fact_id=?", (fact_id,))
        conn.execute("DELETE FROM retractions WHERE fact_id=?", (fact_id,))
        conn.execute("DELETE FROM aliases WHERE canonical_topic='ProbeTopic'")
        conn.commit()
    finally:
        conn.close()


def load(base: str, qps_target: int, seconds: float, workers: int) -> dict:
    """Closed-loop load: `workers` threads fetch back-to-back until the deadline.

    Thread-based stdlib client: asyncio/httpx measured far worse on Windows loopback
    (client-bound), so threads give an honest server measurement.
    Achieved QPS is whatever the prototype sustains; server_latency_ms is the
    fetch path's own timer (the constraint metric), client_roundtrip_ms includes
    HTTP + FastAPI overhead.
    """
    import threading
    import urllib.error
    import urllib.parse
    import urllib.request

    server_lat: list[float] = []
    client_lat: list[float] = []
    statuses: dict[int, int] = {}
    counts = {"total": 0, "tide_ok": 0}
    lock = threading.Lock()
    start = time.perf_counter()
    stop_at = start + seconds

    def worker(w: int) -> None:
        seq = 0
        reader = f"load-w{w}"
        while time.perf_counter() < stop_at:
            topic = TOPICS[(w + seq) % len(TOPICS)]
            seq += 1
            url = base + "/v1/fetch?" + urllib.parse.urlencode({"topic": topic, "reader_id": reader})
            t = time.perf_counter()
            try:
                with urllib.request.urlopen(url, timeout=15) as r:
                    d = json.loads(r.read())
                    with lock:
                        server_lat.append(float(d.get("server_latency_ms", 0)))
                        statuses[r.status] = statuses.get(r.status, 0) + 1
                        if r.headers.get("X-Catalogue-Tide") == "ebb":
                            counts["tide_ok"] += 1
            except Exception:  # noqa: BLE001
                with lock:
                    statuses[0] = statuses.get(0, 0) + 1
            with lock:
                client_lat.append((time.perf_counter() - t) * 1000)
                counts["total"] += 1

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(workers)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    elapsed = time.perf_counter() - start
    return {
        "method": "closed-loop, N threads fetching back-to-back (stdlib urllib)",
        "workers": workers, "target_qps": qps_target,
        "duration_s": round(elapsed, 2), "requests": counts["total"],
        "achieved_qps": round(counts["total"] / elapsed, 1),
        "statuses": statuses, "tide_header_ok": counts["tide_ok"],
        "server_latency_ms": latency_stats(server_lat),
        "client_roundtrip_ms": latency_stats(client_lat),
        "note": "Prototype: SQLite file + in-process hot cache, 3 uvicorn worker processes on one laptop. 50M-fact design (docs/DESIGN_NOTE.pdf) shards this across Redis/Postgres nodes; server_latency_ms is measured inside fetch().",
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--qps", type=int, default=2000)
    ap.add_argument("--seconds", type=float, default=15.0)
    ap.add_argument("--workers", type=int, default=64)
    args = ap.parse_args()
    checks = asyncio.run(smoke(args.base))
    print("SMOKE:", json.dumps(checks, indent=2, ensure_ascii=False), flush=True)
    result = {"smoke": checks, "load": load(args.base, args.qps, args.seconds, args.workers)}
    out = Path(__file__).resolve().parent.parent / "docs" / "load_test.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print("LOAD:", json.dumps(result["load"], indent=2), flush=True)
    print("Wrote", out, flush=True)


if __name__ == "__main__":
    main()
