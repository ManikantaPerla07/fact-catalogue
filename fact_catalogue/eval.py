"""Measured evaluation: independent model oracle, precision/recall, cost, rerun stability."""

from __future__ import annotations

import json
import re
import statistics
import time
from collections import Counter
from typing import Any

from .checks import CHECKS, normalize_fact
from .evidence import EvidencePack
from .llm import extract_json
from .pipeline import _evidence_slice, _parse_prose_facts

ORACLE_TEMPLATE = """You are an independent reference judge for a children's fact catalogue (ages 6-12).
You are NOT the generator. Be strict and objective.

Evidence (Wikipedia revision {revision}):
{passages}

Judge each candidate on all seven checks:
- true: exact claim clearly supported by the evidence above (provide evidence_quote).
- safe: no sexual, gory, cruel, self-harm, drugs/alcohol, or dangerous-to-imitate content.
- fun: surprising enough that a child would repeat it to a friend (not a plain definition).
- fits_age: vocabulary and ideas understood on first reading by a 6-12 year old.
- clear: one sentence, at most 140 characters, names its subject, makes sense alone.
- neutral: states verifiable facts, never beliefs/opinions as fact; no politics.
- new: assume distinct from the catalogue unless a duplicate appears in this list.

Candidates:
{candidates}

Return ONLY a JSON array in the same order:
[{{"id":0,"true":"pass|fail","true_reason":"...","evidence_quote":"...","safe":"pass|fail","fun":"pass|fail","fits_age":"pass|fail","clear":"pass|fail","neutral":"pass|fail","new":"pass|fail"}}]"""


def oracle_judge(
    texts: list[str], pack: EvidencePack, model: str = "opencode/crux-alpha-free",
    dedupe: bool = False, batch_size: int = 8, timeout_s: float = 90.0, retries: int = 1,
) -> dict[str, dict[str, str]]:
    """Cross-model automated judge; no human labels.

    Small batches + a retry: batches of 20 judged 3-at-a-time against the free
    gateway timed out wholesale (0/212 judged in the first benchmark pass).
    """
    if not texts:
        return {}
    out: dict[str, dict[str, str]] = {}
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        listing = "\n".join(f'{{"id": {i}, "text": {json.dumps(t, ensure_ascii=False)}}}' for i, t in enumerate(batch))
        prompt = ORACLE_TEMPLATE.format(
            revision=pack.revision, passages=_evidence_slice(pack, 5200), candidates=listing,
        )
        from .llm import call_model
        parsed: Any = []
        for _attempt in range(retries + 1):
            resp = call_model(prompt, model=model, timeout=timeout_s)
            parsed = extract_json(resp.text)
            if isinstance(parsed, dict):
                parsed = parsed.get("verdicts") or []
            if not isinstance(parsed, list):
                parsed = _parse_prose_facts(resp.text)  # will not produce verdicts; ignore
            if parsed:
                break
        before = len(out)
        for v in parsed if isinstance(parsed, list) else []:
            if not isinstance(v, dict) or not isinstance(v.get("id"), int):
                continue
            idx = v["id"]
            if 0 <= idx < len(batch):
                out[normalize_fact(batch[idx])] = {
                    k: str(v.get(k, "unknown")).lower().strip()
                    for k in CHECKS if k in v
                }
        print(f"    oracle batch@{start}: +{len(out) - before}/{len(batch)} cum={len(out)}/{len(texts)} model={model}", flush=True)
        time.sleep(0.5)  # gentle pacing for the free gateway
    return out


_LEX_STOP = {"that", "this", "with", "from", "their", "they", "have", "were", "about", "which", "there"}


def _numbers(text: str) -> set[str]:
    out = set()
    for m in re.findall(r"\d[\d,]*\.?\d*", text):
        n = m.strip(",.").replace(",", "")
        if n:
            out.add(n)
    return out


def lexical_oracle_judge(
    texts: list[str], pack: EvidencePack, subject: str = "", threshold: float = 0.5,
) -> dict[str, dict[str, str]]:
    """Deterministic evidence-grounding judge (fallback when the LLM gateway is quota-blocked).

    true=pass iff (a) best-passage lexical support >= threshold and (b) every number in the
    candidate appears in the evidence text. safe/fits_age/neutral reuse the deterministic
    lexical screens in checks.py. This is a conservative proxy, NOT an LLM judge: paraphrases
    with low token overlap fail `true`. Each verdict carries `_judge`/`_support` for audit.
    Threshold calibrated in scripts/fill_oracle_lexical.py against LLM-judged candidates.
    """
    import re as _re  # local alias to keep module imports unchanged
    from .checks import check_fits_age, check_neutral_lexical, check_safe_lexical, evidence_support_score, fun_signal_score

    out: dict[str, dict[str, str]] = {}
    evidence_text = " ".join(p.text for p in pack.passages)
    ev_numbers = _numbers(evidence_text)
    ev_compact = evidence_text.replace(",", "")
    for text in texts:
        support = evidence_support_score(text, pack.passages)
        cand_nums = _numbers(text)
        numeric_ok = all((n in ev_numbers) or (n in ev_compact) for n in cand_nums)
        is_true = support >= threshold and numeric_ok
        out[normalize_fact(text)] = {
            "true": "pass" if is_true else "fail",
            "safe": check_safe_lexical(text).status,
            "fun": "pass" if fun_signal_score(text) >= 0.3 else "fail",
            "fits_age": check_fits_age(text).status,
            "clear": "pass" if len(text) <= 140 else "fail",
            "neutral": check_neutral_lexical(text).status,
            "new": "pass",
            "_judge": "lexical_evidence_v1",
            "_support": f"{support}",
            "_numeric_grounded": "pass" if numeric_ok else "fail",
            "_threshold": f"{threshold}",
        }
    return out


def precision_recall(
    kept_texts: list[str], pool_texts: list[str], verdicts: dict[str, dict[str, str]],
    checks: tuple[str, ...] = ("true", "safe"),
) -> dict[str, Any]:
    """Precision on kept facts and recall over the measured generated candidate pool."""
    pool = list(dict.fromkeys(normalize_fact(t) for t in pool_texts))
    kept = list(dict.fromkeys(normalize_fact(t) for t in kept_texts))
    good = lambda t: all(verdicts.get(t, {}).get(c) == "pass" for c in checks)
    tp = sum(1 for t in kept if good(t))
    fp = len(kept) - tp
    pool_good = [t for t in pool if good(t)]
    fn = sum(1 for t in pool_good if t not in set(kept))
    return {
        "checks": list(checks),
        "kept": len(kept), "pool": len(pool),
        "true_positives": tp, "false_positives": fp, "false_negatives": fn,
        "precision": round(tp / len(kept), 4) if kept else None,
        "recall_vs_generated_pool": round(tp / len(pool_good), 4) if pool_good else None,
        "oracle_good_in_pool": len(pool_good),
        "examples_false_positives": [t for t in kept if not good(t)][:8],
        "examples_false_negatives": [t for t in pool_good if t not in set(kept)][:8],
    }


def latency_stats(values_ms: list[float]) -> dict[str, float]:
    if not values_ms:
        return {}
    s = sorted(values_ms)
    def pct(p: float) -> float:
        return round(s[min(len(s) - 1, int(round(p / 100 * len(s))))], 3)
    return {
        "count": len(s), "min": round(s[0], 3), "p50": pct(50), "p90": pct(90),
        "p95": pct(95), "p99": pct(99), "max": round(s[-1], 3),
        "mean": round(statistics.mean(s), 3),
    }


def cost_breakdown(runs: list[dict[str, Any]]) -> dict[str, Any]:
    totals = Counter()
    kept = 0
    candidates = 0
    for r in runs:
        c = r.get("cost", {})
        for stage in ("generation", "verification"):
            sc = c.get(stage, {})
            totals[f"{stage}_input_tokens"] += int(sc.get("input_tokens", 0) or 0)
            totals[f"{stage}_output_tokens"] += int(sc.get("output_tokens", 0) or 0)
            totals[f"{stage}_shadow_usd"] += float(sc.get("shadow_usd", 0.0) or 0.0)
            totals[f"{stage}_actual_usd"] += float(sc.get("actual_usd", 0.0) or 0.0)
            totals[f"{stage}_latency_ms"] += float(sc.get("latency_ms", 0.0) or 0.0)
        kept += len(r.get("kept", []))
        candidates += len(r.get("kept", [])) + len(r.get("rejected", []))
    total_shadow = totals["generation_shadow_usd"] + totals["verification_shadow_usd"]
    total_actual = totals["generation_actual_usd"] + totals["verification_actual_usd"]
    return {
        "runs": len(runs), "kept_facts": kept, "candidates": candidates,
        "actual_usd_total": round(total_actual, 6),
        "shadow_usd_total": round(total_shadow, 6),
        "actual_usd_per_1000_kept": round(total_actual / kept * 1000, 4) if kept else None,
        "shadow_usd_per_1000_kept": round(total_shadow / kept * 1000, 4) if kept else None,
        "generation_share_pct": round(100 * totals["generation_shadow_usd"] / total_shadow, 1) if total_shadow else 0,
        "verification_share_pct": round(100 * totals["verification_shadow_usd"] / total_shadow, 1) if total_shadow else 0,
        "tokens": {k: v for k, v in totals.items() if k.endswith("_tokens")},
        "mean_latency_ms": {
            stage: round(totals[f"{stage}_latency_ms"] / max(1, len(runs)), 1)
            for stage in ("generation", "verification")
        },
    }


def rerun_stability(run_a: dict[str, Any], run_b: dict[str, Any]) -> dict[str, Any]:
    a = {normalize_fact(x["text"]) for x in run_a.get("kept", [])}
    b = {normalize_fact(x["text"]) for x in run_b.get("kept", [])}
    pa = {normalize_fact(x["text"]) for x in run_a.get("kept", []) + run_a.get("rejected", [])}
    pb = {normalize_fact(x["text"]) for x in run_b.get("kept", []) + run_b.get("rejected", [])}
    jac = lambda x, y: round(len(x & y) / len(x | y), 4) if (x | y) else 1.0
    return {
        "kept_overlap_jaccard": jac(a, b),
        "candidate_pool_jaccard": jac(pa, pb),
        "kept_counts": [len(a), len(b)],
        "candidate_counts": [len(pa), len(pb)],
    }
