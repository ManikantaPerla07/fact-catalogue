"""Prototype catalogue: SQLite system of record + in-memory hot topic cache.

Concurrency model (mirrors the production design in docs/DESIGN_NOTE.pdf):
  * hot topic cache is lock-free for readers; writers update it under a short lock
  * reader history is write-behind: in-memory map is authoritative during a run and
    flushed to SQLite once a second in one batched transaction
  * an external writer (e.g. scripts/run_sample.py) is picked up by a throttled
    file-mtime check, so a running service sees newly ingested facts within ~1 s
"""

from __future__ import annotations

import atexit
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .aliases import AliasResolver
from .checks import fact_tokens, hamming, jaccard, normalize_fact, simhash64
from .config import DB_PATH, LUMEN_REF, NEAR_DUP_JACCARD

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
  fact_id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  norm_text TEXT NOT NULL UNIQUE,
  simhash INTEGER NOT NULL,
  canonical_topic TEXT NOT NULL,
  qid TEXT NOT NULL DEFAULT '',
  sense TEXT NOT NULL DEFAULT '',
  age_min INTEGER NOT NULL DEFAULT 6,
  age_max INTEGER NOT NULL DEFAULT 12,
  safety_tier TEXT NOT NULL DEFAULT 'standard',
  score REAL NOT NULL DEFAULT 0.0,
  status TEXT NOT NULL DEFAULT 'active',
  evidence_json TEXT NOT NULL DEFAULT '[]',
  checks_json TEXT NOT NULL DEFAULT '{}',
  cost_json TEXT NOT NULL DEFAULT '{}',
  provenance_json TEXT NOT NULL DEFAULT '{}',
  lumen_ref TEXT NOT NULL DEFAULT 'K7-heron',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_facts_topic ON facts(canonical_topic, status, score DESC);
CREATE INDEX IF NOT EXISTS idx_facts_simhash ON facts(simhash);
CREATE INDEX IF NOT EXISTS idx_facts_status ON facts(status);

CREATE TABLE IF NOT EXISTS aliases (
  alias TEXT NOT NULL,
  canonical_topic TEXT NOT NULL,
  qid TEXT NOT NULL DEFAULT '',
  sense TEXT NOT NULL DEFAULT '',
  weight REAL NOT NULL DEFAULT 1.0,
  lumen_ref TEXT NOT NULL DEFAULT 'K7-heron',
  PRIMARY KEY(alias, canonical_topic)
);

CREATE TABLE IF NOT EXISTS reader_seen (
  reader_id TEXT NOT NULL,
  fact_id INTEGER NOT NULL,
  seen_at REAL NOT NULL,
  PRIMARY KEY(reader_id, fact_id)
);

CREATE TABLE IF NOT EXISTS retractions (
  fact_id INTEGER NOT NULL,
  reason TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY(fact_id)
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at REAL NOT NULL
);
"""


class CatalogueStore:
    def __init__(self, db_path: str | Any = DB_PATH, cache_size: int = 200):
        self.db_path = str(db_path)
        self._is_memory = self.db_path == ":memory:"
        if not self._is_memory:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()       # hot cache + writes + retraction set
        self._seen_lock = threading.RLock()  # reader history maps
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self._hot: dict[str, list[dict[str, Any]]] = {}
        self._cache_size = cache_size
        self._retracted: set[int] = {
            int(r[0]) for r in self.conn.execute("SELECT fact_id FROM retractions")
        }
        self._seen_cache: dict[str, set[int]] = {}
        self._pending_seen: dict[str, set[int]] = {}
        self.resolver = AliasResolver(self.alias_rows())
        self._reload_hot()
        self._db_mtime = self._mtime()
        self._refresh_at = 0.0
        self._stop = threading.Event()
        self._flusher = threading.Thread(target=self._flush_loop, daemon=True, name="seen-flusher")
        self._flusher.start()
        atexit.register(self.close)

    # ---------- maintenance ----------

    def _mtime(self) -> float:
        if self._is_memory:
            return 0.0
        try:
            return os.path.getmtime(self.db_path)
        except OSError:
            return 0.0

    def _reload_hot(self) -> None:
        rows = self.conn.execute(
            "SELECT fact_id, text, norm_text, simhash, canonical_topic, qid, sense, "
            "age_min, age_max, safety_tier, score, status FROM facts "
            "WHERE status='active' ORDER BY canonical_topic, score DESC, fact_id ASC"
        ).fetchall()
        by_topic: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            d = dict(r)
            if d["fact_id"] in self._retracted:
                continue
            by_topic.setdefault(d["canonical_topic"], []).append(d)
        self._hot = by_topic
        self._db_mtime = self._mtime()

    def _maybe_refresh(self) -> None:
        """Pick up facts written by another process (throttled to 1/s)."""
        if self._is_memory:
            return
        now = time.monotonic()
        if now < self._refresh_at:
            return
        self._refresh_at = now + 1.0
        m = self._mtime()
        if m and m > self._db_mtime + 1e-4:
            with self._lock:
                self._reload_hot()
                self.resolver = AliasResolver(self.alias_rows())

    def _flush_loop(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self._flush_seen()
            except Exception:  # noqa: BLE001
                pass

    def _flush_seen(self) -> None:
        with self._seen_lock:
            if not self._pending_seen:
                return
            batch = [(r, fid) for r, fs in self._pending_seen.items() for fid in fs]
            self._pending_seen.clear()
        if not batch:
            return
        now = time.time()
        if self._is_memory:
            with self._lock:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO reader_seen(reader_id,fact_id,seen_at) VALUES(?,?,?)",
                    [(r, f, now) for r, f in batch],
                )
                self.conn.commit()
        else:
            rc = sqlite3.connect(self.db_path, timeout=5.0)
            try:
                rc.executemany(
                    "INSERT OR IGNORE INTO reader_seen(reader_id,fact_id,seen_at) VALUES(?,?,?)",
                    [(r, f, now) for r, f in batch],
                )
                rc.commit()
            finally:
                rc.close()

    def close(self) -> None:
        self._stop.set()
        try:
            self._flush_seen()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass

    # ---------- read side ----------

    def alias_rows(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM aliases")]

    def stats(self) -> dict[str, Any]:
        self._maybe_refresh()
        with self._lock:
            facts = self.conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            active = self.conn.execute("SELECT COUNT(*) FROM facts WHERE status='active'").fetchone()[0]
            topics = self.conn.execute("SELECT COUNT(DISTINCT canonical_topic) FROM facts").fetchone()[0]
            aliases = self.conn.execute("SELECT COUNT(*) FROM aliases").fetchone()[0]
        with self._seen_lock:
            readers = len(self._seen_cache)
        return {
            "facts": facts, "active_facts": active, "topics": topics,
            "aliases": aliases, "readers_with_history": readers,
            "retractions": len(self._retracted), "hot_topics": len(self._hot),
            "db_path": self.db_path,
        }

    def _load_seen(self, reader_id: str) -> set[int]:
        ids: set[int] = set()
        if self._is_memory:
            with self._lock:
                rows = self.conn.execute(
                    "SELECT fact_id FROM reader_seen WHERE reader_id=?", (reader_id,)
                ).fetchall()
        else:
            rc = sqlite3.connect(self.db_path, timeout=5.0)
            try:
                rows = rc.execute(
                    "SELECT fact_id FROM reader_seen WHERE reader_id=?", (reader_id,)
                ).fetchall()
            finally:
                rc.close()
        ids = {int(r[0]) for r in rows}
        return ids

    def _seen(self, reader_id: str) -> set[int]:
        with self._seen_lock:
            cached = self._seen_cache.get(reader_id)
            pending = set(self._pending_seen.get(reader_id, ()))
        if cached is not None:
            return cached | pending if pending else cached
        ids = self._load_seen(reader_id) | pending
        with self._seen_lock:
            merged = self._seen_cache.setdefault(reader_id, set())
            merged |= ids
            if len(self._seen_cache) > 200_000:
                for _ in range(50_000):
                    self._seen_cache.pop(next(iter(self._seen_cache)), None)
            return merged

    def record_seen(self, reader_id: str, fact_ids: list[int]) -> None:
        if not reader_id or not fact_ids:
            return
        with self._seen_lock:
            seen = self._seen_cache.setdefault(reader_id, set())
            pending = self._pending_seen.setdefault(reader_id, set())
            for fid in fact_ids:
                if fid not in seen:
                    seen.add(fid)
                    pending.add(fid)

    def get_fact(self, fact_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM facts WHERE fact_id=?", (fact_id,)).fetchone()
        return dict(row) if row else None

    def audit(self, fact_id: int) -> dict[str, Any]:
        row = self.get_fact(fact_id)
        if not row:
            return {"error": "not_found", "fact_id": fact_id}
        for k in ("evidence", "checks", "cost", "provenance"):
            try:
                row[k] = json.loads(row.pop(f"{k}_json"))
            except (ValueError, KeyError):
                row[k] = {}
        row["retracted"] = bool(
            row["status"] == "retracted" or fact_id in self._retracted
        )
        row["lumenRef"] = LUMEN_REF
        return row

    # ---------- write side ----------

    def register_aliases(self, entries: list[dict[str, Any]]) -> None:
        with self._lock:
            for e in entries:
                self.conn.execute(
                    "INSERT OR REPLACE INTO aliases(alias,canonical_topic,qid,sense,weight,lumen_ref) "
                    "VALUES(?,?,?,?,?,?)",
                    (e["alias"].lower(), e["canonical_topic"], e.get("qid", ""),
                     e.get("sense", ""), float(e.get("weight", 1.0)), LUMEN_REF),
                )
            self.conn.commit()
            self.resolver = AliasResolver(self.alias_rows())
            self._db_mtime = self._mtime()

    def find_near_duplicates(self, text: str) -> list[dict[str, Any]]:
        sh = simhash64(text)
        norm = normalize_fact(text)
        toks = fact_tokens(text)
        hits: list[dict[str, Any]] = []
        with self._lock:
            # Prototype: linear scan. At 50M facts this is an LSH band lookup.
            rows = self.conn.execute(
                "SELECT fact_id, text, simhash, status FROM facts"
            )
            for r in rows:
                d = dict(r)
                if d["status"] != "active":
                    continue
                # Decision by stemmed-token Jaccard; SimHash is the at-scale LSH
                # pre-filter and is too jumpy to gate very short facts.
                if normalize_fact(d["text"]) == norm or jaccard(
                    toks, fact_tokens(d["text"])
                ) >= NEAR_DUP_JACCARD:
                    hits.append(d)
        return hits

    def insert_fact(self, fact: dict[str, Any]) -> dict[str, Any]:
        """Insert a checked fact; refuse exact or near duplicates."""
        text = fact["text"].strip()
        sh = simhash64(text)
        norm = normalize_fact(text)
        with self._lock:
            dup = self.conn.execute(
                "SELECT fact_id, text FROM facts WHERE norm_text=?", (norm,)
            ).fetchone()
            if dup:
                return {"inserted": False, "reason": "duplicate_exact", "existing_fact_id": dup["fact_id"]}
            rows = self.conn.execute(
                "SELECT fact_id, text, simhash FROM facts WHERE status='active'"
            ).fetchall()
            toks = fact_tokens(text)
            for r in rows:
                if jaccard(toks, fact_tokens(r["text"])) >= NEAR_DUP_JACCARD:
                    return {
                        "inserted": False, "reason": "duplicate_near",
                        "existing_fact_id": r["fact_id"],
                    }
            cur = self.conn.execute(
                "INSERT INTO facts(text,norm_text,simhash,canonical_topic,qid,sense,age_min,age_max,"
                "safety_tier,score,status,evidence_json,checks_json,cost_json,provenance_json,lumen_ref,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    text, norm, sh, fact["canonical_topic"], fact.get("qid", ""),
                    fact.get("sense", ""), int(fact.get("age_min", 6)), int(fact.get("age_max", 12)),
                    fact.get("safety_tier", "standard"), float(fact.get("score", 0.0)),
                    "active", json.dumps(fact.get("evidence", []), ensure_ascii=False),
                    json.dumps(fact.get("checks", {}), ensure_ascii=False),
                    json.dumps(fact.get("cost", {}), ensure_ascii=False),
                    json.dumps(fact.get("provenance", {}), ensure_ascii=False),
                    LUMEN_REF, time.time(),
                ),
            )
            fid = int(cur.lastrowid)
            self.conn.commit()
            hot_entry = {
                "fact_id": fid, "text": text, "norm_text": norm, "simhash": sh,
                "canonical_topic": fact["canonical_topic"], "qid": fact.get("qid", ""),
                "sense": fact.get("sense", ""), "age_min": int(fact.get("age_min", 6)),
                "age_max": int(fact.get("age_max", 12)),
                "safety_tier": fact.get("safety_tier", "standard"),
                "score": float(fact.get("score", 0.0)), "status": "active",
            }
            lst = self._hot.setdefault(fact["canonical_topic"], [])
            lst.append(hot_entry)
            lst.sort(key=lambda x: (-x["score"], x["fact_id"]))
            self._db_mtime = self._mtime()
            extra = fact.get("aliases") or []
            if extra:
                for e in extra:
                    self.conn.execute(
                        "INSERT OR REPLACE INTO aliases(alias,canonical_topic,qid,sense,weight,lumen_ref) "
                        "VALUES(?,?,?,?,?,?)",
                        (e["alias"].lower(), e["canonical_topic"], e.get("qid", ""),
                         e.get("sense", ""), float(e.get("weight", 1.0)), LUMEN_REF),
                    )
                self.conn.commit()
                self.resolver = AliasResolver(self.alias_rows())
                self._db_mtime = self._mtime()
            return {"inserted": True, "fact_id": fid}

    def retract(self, fact_id: int, reason: str = "flagged") -> dict[str, Any]:
        """Global kill switch: removes the fact from every response immediately."""
        with self._lock:
            self.conn.execute("UPDATE facts SET status='retracted' WHERE fact_id=?", (fact_id,))
            self.conn.execute(
                "INSERT OR REPLACE INTO retractions(fact_id,reason,created_at) VALUES(?,?,?)",
                (fact_id, reason, time.time()),
            )
            self.conn.execute(
                "INSERT INTO audit_log(event,payload_json,created_at) VALUES(?,?,?)",
                ("retract", json.dumps({"fact_id": fact_id, "reason": reason}), time.time()),
            )
            self.conn.commit()
            self._retracted.add(fact_id)
            for topic, lst in list(self._hot.items()):
                if any(x["fact_id"] == fact_id for x in lst):
                    self._hot[topic] = [x for x in lst if x["fact_id"] != fact_id]
            self._db_mtime = self._mtime()
        return {"fact_id": fact_id, "status": "retracted", "reason": reason}

    def retractions(self) -> set[int]:
        return set(self._retracted)

    # ---------- fetch ----------

    def fetch(
        self,
        topic: str,
        reader_id: str = "anonymous",
        age_min: int = 6,
        age_max: int = 12,
        safety: str = "standard",
        limit: int = 10,
        sense_hint: str = "",
        mark_seen: bool = True,
    ) -> dict[str, Any]:
        """Millisecond fetch: hot-cache lookup, age/safety filter, seen filter, ranking."""
        start = time.perf_counter()
        self._maybe_refresh()
        resolver = self.resolver
        senses, match_type = resolver.resolve(topic, sense_hint)
        if not senses and topic.strip().lower() in self._hot:
            senses = [{"canonical": topic.strip(), "qid": "", "sense": "", "wiki_title": ""}]
        disambiguation = [
            {"canonical": s.get("canonical", ""), "qid": s.get("qid", ""),
             "sense": s.get("sense", ""), "wiki_title": s.get("wiki_title", "")}
            for s in senses[:6]
        ]
        retracted = set(self._retracted)
        seen = self._seen(reader_id) if reader_id and reader_id != "anonymous" else frozenset()
        candidates: list[dict[str, Any]] = []
        for s in senses:
            rows = self._hot.get(s.get("canonical", ""))
            if not rows:
                continue
            for r in rows:
                cand = dict(r)
                cand["sense"] = cand.get("sense") or s.get("sense", "")
                cand["qid"] = cand.get("qid") or s.get("qid", "")
                candidates.append(cand)
        out: list[dict[str, Any]] = []
        picked_ids: list[int] = []
        for r in sorted(candidates, key=lambda x: (-x["score"], x["fact_id"])):
            fid = int(r["fact_id"])
            if fid in retracted or fid in seen or fid in picked_ids:
                continue
            if r["age_max"] < age_min or r["age_min"] > age_max:
                continue
            if safety in ("strict", "gentle") and r["safety_tier"] == "mild":
                continue
            if safety == "strict" and r["safety_tier"] not in ("standard", "gentle"):
                continue
            out.append({
                "fact_id": fid,
                "text": r["text"],
                "score": r["score"],
                "canonical_topic": r["canonical_topic"],
                "sense": r.get("sense", ""),
                "qid": r.get("qid", ""),
                "age_min": r["age_min"],
                "age_max": r["age_max"],
                "safety_tier": r["safety_tier"],
                "evidence_url": f"/v1/audit/{fid}",
                "lumenRef": LUMEN_REF,
            })
            picked_ids.append(fid)
            if len(out) >= max(1, min(limit, 50)):
                break
        if mark_seen and reader_id and reader_id != "anonymous" and picked_ids:
            self.record_seen(reader_id, picked_ids)
        elapsed = round((time.perf_counter() - start) * 1000, 3)
        return {
            "topic": topic,
            "matched_topic": senses[0].get("canonical", "") if senses else "",
            "match_type": match_type,
            "senses": disambiguation,
            "ambiguous": len({(s.get("qid") or s.get("canonical")) for s in senses}) > 1,
            "reader_id": reader_id,
            "age_band": [age_min, age_max],
            "safety": safety,
            "facts": out,
            "count": len(out),
            "server_latency_ms": elapsed,
            "lumenRef": LUMEN_REF,
        }
