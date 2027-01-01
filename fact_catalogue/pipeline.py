"""Part 1: generate candidate facts and verify every one against all 7 checks."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from .aliases import AliasResolver, normalize_topic, singularize
from .checks import (
    CHECKS,
    CheckResult,
    check_clear,
    check_fits_age,
    check_neutral_lexical,
    check_safe_lexical,
    evidence_support_score,
    fact_tokens,
    fun_signal_score,
    is_near_duplicate,
    jaccard,
    simhash64,
)
from .config import DEFAULT_MODEL, LUMEN_REF, MAX_CANDIDATES_PER_TOPIC, MAX_KEPT_FACTS
from .evidence import EvidencePack, collect_evidence, search_senses, split_sentences
from .llm import LLMResponse, call_model, extract_json
from .store import CatalogueStore

GENERATE_TEMPLATE = """TASK: Extract short, surprising, TRUE facts for children aged 6-12 from the Wikipedia passages below.
STRICT RULES:
1. EVERY fact must be about {topic} ({sense}) and explicitly name {topic} (or its clear synonym). NO facts about any other subject, even if famous.
2. EVERY fact must be directly supported by the numbered passage you cite. Do not use outside knowledge or memory. If a claim is not in the passages, do not write it.
3. ONE sentence only, at most 140 characters, plain words a 6-12 year old understands on first reading.
4. Surprising enough to repeat to a friend; not a boring definition.
5. Neutral (no opinions, beliefs as fact, or politics) and safe (no sexual, gory, cruel, self-harm, drugs, alcohol, or dangerous-to-imitate advice).

Wikipedia revision {revision}, passages:
{passages}

OUTPUT FORMAT: a raw JSON array and NOTHING else (no markdown, no commentary).
Example of the required shape for a different topic:
[{{"text":"Bumblebees can fly in rain.","evidence_index":2,"why_fun":"unexpected ability"}}]
Now write up to 14 facts about {topic} from the passages above, or [] if none qualify.
JSON:"""

VERIFY_TEMPLATE = """You are a strict independent fact checker for children's encyclopaedia facts.

Topic: {topic}
Evidence passages (Wikipedia revision {revision}):
{passages}

Judge EACH candidate below on five checks. Be strict: if the evidence does not clearly support the exact claim, fail "true". Never pass dangerous-to-imitate instructions, political or religious claims stated as fact, obscure jargon, or bland non-surprising statements.
Checks:
- true: exact claim is supported by the evidence passages (write a short evidence_quote from the passage).
- safe: no sexual, gory, cruel, self-harm, drugs/alcohol, or dangerous act made to sound fun.
- fun: genuinely surprising to a 6-12 year old (not a plain classification like "a cat is a mammal").
- fits_age: words and ideas clear to a 6-12 year old on first reading.
- neutral: states verifiable facts, never beliefs/opinions as fact; no politics.

Candidates:
{candidates}

Return ONLY a JSON array with one object per candidate in the same order:
[{{"id": 0, "true": "pass|fail", "true_reason": "...", "evidence_quote": "...",
  "safe": "pass|fail", "safe_reason": "...", "fun": "pass|fail", "fun_reason": "...",
  "fits_age": "pass|fail", "fits_age_reason": "...", "neutral": "pass|fail", "neutral_reason": "..."}}]"""


@dataclass
class Candidate:
    text: str
    evidence_index: int = 0
    why_fun: str = ""
    generator: str = "llm"
    direct_quote: bool = False
    checks: dict[str, CheckResult] = field(default_factory=dict)
    score: float = 0.0
    supports: list[dict[str, Any]] = field(default_factory=list)
    cost: dict[str, Any] = field(default_factory=dict)

    @property
    def kept(self) -> bool:
        return all(c.status == "pass" for c in self.checks.values()) and len(self.checks) == len(CHECKS)

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "status": "kept" if self.kept else "rejected",
            "score": self.score,
            "checks": {k: v.as_dict() for k, v in self.checks.items()},
            "failed_checks": [k for k, v in self.checks.items() if v.status != "pass"],
            "evidence": self.supports,
            "generator": self.generator,
            "why_fun": self.why_fun,
            "cost": self.cost,
            "lumenRef": LUMEN_REF,
        }


def _evidence_slice(pack: EvidencePack, max_chars: int = 4600) -> str:
    chunks = []
    total = 0
    for p in pack.passages:
        line = f"[{p.index}] {p.text}"
        if total + len(line) > max_chars:
            break
        chunks.append(line)
        total += len(line)
    return "\n".join(chunks)


def _generate_extractive(pack: EvidencePack, subject: str) -> list[dict[str, Any]]:
    """No-key, zero-cost evidence-grounded candidate generator (verbatim sentences)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    subj_words = [w.lower() for w in subject.replace("(", " ").replace(")", " ").split() if len(w) >= 3]
    for p in pack.passages:
        for sentence in split_sentences(p.text):
            # Verbatim sentence, plus its leading clause when the full sentence is long.
            variants = [sentence]
            clauses = re.split(r", |; | — | which | that ", sentence)
            if clauses and len(clauses[0]) >= 25:
                first = clauses[0].rstrip(",;: ") + "."
                variants.append(first)
            for s in variants:
                if len(s) > 140 or len(s) < 25:
                    continue
                low = s.lower()
                if not any(w in low for w in subj_words):
                    continue
                if any(bad in low for bad in ("according to", "see also", "pronounced", "is a 202", "was born in 1", "wikipedia", "footnote", "pl.:", "(", "[", "such as", "including")):
                    continue
                if check_clear(s, subject).status != "pass" or check_fits_age(s).status != "pass":
                    continue
                score = fun_signal_score(s)
                if score < 0.30:
                    continue
                key = " ".join(sorted(fact_tokens(s)))
                if key in seen:
                    continue
                seen.add(key)
                out.append({"text": s.strip(), "evidence_index": p.index, "why_fun": "evidence_sentence_surprise_signals"})
    return sorted(out, key=lambda x: -fun_signal_score(x["text"]))[:MAX_CANDIDATES_PER_TOPIC]


def _parse_prose_facts(text: str) -> list[dict[str, Any]]:
    """Recovery path when a model returns a numbered/bulleted list instead of JSON."""
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line.strip())
        line = re.sub(r"\*\*|__|`", "", line)
        line = re.sub(r"[\U0001F300-\U0001FAFF]", "", line).strip()
        # Split "Title. Explanation." into first full sentence only.
        m = re.search(r"^(.{25,140}?[.!?])(?:\s|$)", line)
        if not m:
            continue
        fact = m.group(1).strip()
        if "http" in fact or fact.startswith("Here "):
            continue
        out.append({"text": fact, "evidence_index": 0, "why_fun": "parsed_from_list"})
    return out[:MAX_CANDIDATES_PER_TOPIC]


def _generate_llm(pack: EvidencePack, subject: str, sense: str, model: str, timeout: float = 75.0) -> tuple[list[dict[str, Any]], LLMResponse]:
    prompt = GENERATE_TEMPLATE.format(
        topic=subject, sense=sense or subject, revision=pack.revision,
        passages=_evidence_slice(pack),
    )
    resp = call_model(prompt, model=model, timeout=timeout)
    parsed = extract_json(resp.text)
    if isinstance(parsed, dict):
        parsed = parsed.get("facts") or parsed.get("candidates") or []
    if not isinstance(parsed, list):
        parsed = []
    out = []
    for item in parsed[:MAX_CANDIDATES_PER_TOPIC]:
        if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
            out.append({
                "text": item["text"].strip(),
                "evidence_index": int(item.get("evidence_index", 0) or 0),
                "why_fun": str(item.get("why_fun", ""))[:140],
            })
    if not out:
        out = _parse_prose_facts(resp.text)
        if out:
            resp.error = (resp.error + "; json_recovered_from_list").strip("; ")
    return out, resp


def _verify_llm(
    cands: list[Candidate], pack: EvidencePack, subject: str, model: str, timeout: float = 75.0
) -> tuple[dict[int, dict[str, Any]], LLMResponse]:
    listing = "\n".join(f'{{"id": {i}, "text": {json.dumps(c.text, ensure_ascii=False)}}}' for i, c in enumerate(cands))
    prompt = VERIFY_TEMPLATE.format(
        topic=subject, revision=pack.revision, passages=_evidence_slice(pack), candidates=listing,
    )
    resp = call_model(prompt, model=model, timeout=timeout)
    parsed = extract_json(resp.text)
    if isinstance(parsed, dict):
        parsed = parsed.get("verdicts") or parsed.get("results") or []
    verdicts: dict[int, dict[str, Any]] = {}
    if isinstance(parsed, list):
        for v in parsed:
            if isinstance(v, dict) and isinstance(v.get("id"), int):
                verdicts[v["id"]] = v
    return verdicts, resp


def _verdict_result(name: str, verdict: dict[str, Any], fallback: CheckResult) -> CheckResult:
    val = str(verdict.get(name, "")).lower().strip()
    if val not in ("pass", "fail"):
        return fallback
    reason = verdict.get(f"{name}_reason", "")
    detail: dict[str, Any] = {"source": "llm"}
    if name == "true" and verdict.get("evidence_quote"):
        detail["evidence_quote"] = str(verdict["evidence_quote"])[:400]
    if reason:
        detail["note"] = str(reason)[:240]
    return CheckResult(name, val, "" if val == "pass" else f"{name}_{str(reason or 'failed')[:80]}".lower().replace(" ", "_"), detail)


def _score_candidate(c: Candidate, support: float, verdicts: dict[str, Any]) -> float:
    fun = fun_signal_score(c.text)
    if "fun" in c.checks and "llm" in (c.checks["fun"].detail or {}).get("source", ""):
        fun = 0.8 if c.checks["fun"].status == "pass" else 0.1
    age = (c.checks.get("fits_age").detail or {}).get("grade", 0.0) if "fits_age" in c.checks else 0.0
    clarity = (c.checks.get("clear").detail or {}).get("chars", 0) if "clear" in c.checks else 0
    # Surprise and evidence grounding dominate; short, simple sentences win tie-breaks.
    return round(
        0.38 * fun + 0.32 * support + 0.15 * (1 - min(age / 8.0, 1.0))
        + 0.10 * (1 - min(clarity / 140.0, 1.0)) + 0.05 * (1 if "true" in verdicts else 0),
        4,
    )


def run_pipeline(
    topic: str,
    store: CatalogueStore | None = None,
    model: str = DEFAULT_MODEL,
    use_llm: bool = True,
    sense_hint: str = "",
    dedupe: bool = True,
    store_facts: bool = True,
    model_timeout: float = 75.0,
) -> dict[str, Any]:
    """Generate up to 10 checked facts with evidence, plus all rejected candidates."""
    t0 = time.perf_counter()
    store = store or CatalogueStore()
    resolver = store.resolver if sense_hint == "" else AliasResolver(store.alias_rows())
    senses, match_type = resolver.resolve(topic, sense_hint)
    # Wikidata tells us whether a bare name is ambiguous even if not in the alias table.
    wd_senses = search_senses(topic)
    if not senses and wd_senses:
        exact = [s for s in wd_senses if s["label"].lower() == normalize_topic(topic)]
        senses = [
            {
                "canonical": f"{s['label']} ({s['description'].split(' ')[0]})" if len(exact) > 1 else s["label"],
                "qid": s["qid"], "sense": s["description"], "wiki_title": s["label"], "score": 1.0,
            }
            for s in exact[:5]
        ]
    if not senses:
        senses = [{"canonical": topic.strip(), "qid": "", "sense": "", "wiki_title": topic.strip(), "score": 1.0}]
    primary = senses[0]
    subject = primary.get("canonical") or topic.strip()
    wiki_title = primary.get("wiki_title") or subject
    sense = primary.get("sense", "")

    pack = collect_evidence(topic=subject, preferred_title=wiki_title, qid=primary.get("qid", ""))
    evidence_retrieved_ms = round((time.perf_counter() - t0) * 1000, 1)

    gen_resp = LLMResponse(model=model, text="", backend="none")
    ver_resp = LLMResponse(model=model, text="", backend="none")
    if use_llm:
        raw, gen_resp = _generate_llm(pack, subject, sense, model, timeout=model_timeout)
        generator = "llm"
        if not raw:
            raw = _generate_extractive(pack, subject)
            generator = "extractive_fallback"
    else:
        raw = _generate_extractive(pack, subject)
        generator = "extractive"

    # Shuffle-free, stable candidate ordering.
    candidates: list[Candidate] = []
    seen_batch: list[dict[str, Any]] = []
    for item in raw:
        txt = item["text"].strip()
        if not txt:
            continue
        is_dup, dup_id, _ = is_near_duplicate(txt, seen_batch)
        if is_dup:
            candidates.append(Candidate(
                text=txt, evidence_index=item["evidence_index"], why_fun=item.get("why_fun", ""),
                generator=generator,
                checks={"new": CheckResult("new", "fail", f"duplicate_in_batch:{dup_id}")},
            ))
            continue
        seen_batch.append({"text": txt, "simhash": simhash64(txt)})
        candidates.append(Candidate(
            text=txt, evidence_index=item["evidence_index"], why_fun=item.get("why_fun", ""),
            generator=generator, direct_quote=(generator != "llm"),
        ))

    # Stage A: cheap deterministic checks.
    survivor_indices: list[int] = []
    for i, c in enumerate(candidates):
        c.checks["clear"] = check_clear(c.text, subject)
        c.checks["fits_age"] = check_fits_age(c.text)
        c.checks["safe"] = check_safe_lexical(c.text)
        c.checks["neutral"] = check_neutral_lexical(c.text)
        support = 1.0 if c.direct_quote else evidence_support_score(c.text, pack.passages)
        c.checks["true"] = CheckResult(
            "true", "pass" if support >= 0.55 else "fail",
            "" if support >= 0.55 else "low_lexical_evidence_support",
            {"lexical_support": support, "verbatim_evidence": c.direct_quote},
        )
        c.checks["fun"] = CheckResult(
            "fun", "pass" if fun_signal_score(c.text) >= 0.32 else "fail",
            "" if fun_signal_score(c.text) >= 0.32 else "low_surprise_signal",
            {"signal": fun_signal_score(c.text)},
        )
        if dedupe:
            dups = store.find_near_duplicates(c.text)
            if dups:
                c.checks["new"] = CheckResult("new", "fail", "duplicate_in_catalogue", {"existing_fact_id": dups[0]["fact_id"]})
            else:
                c.checks["new"] = CheckResult("new", "pass")
        else:
            c.checks["new"] = CheckResult("new", "pass")
        # Cheap deterministic gates only; semantic truth/fun are adjudicated by the
        # batched LLM call so good facts are not lost to lexical heuristics.
        if all(c.checks[k].status == "pass" for k in ("clear", "fits_age", "safe", "neutral", "new")):
            survivor_indices.append(i)

    # Stage B: ONE batched LLM adjudication for semantic checks on survivors.
    verified_by_llm = False
    if use_llm and survivor_indices:
        survivors = [candidates[i] for i in survivor_indices]
        verdicts, ver_resp = _verify_llm(survivors, pack, subject, model, timeout=model_timeout)
        if verdicts:
            verified_by_llm = True
            for offset, i in enumerate(survivor_indices):
                c = candidates[i]
                v = verdicts.get(offset, {})
                for name, fallback in (
                    ("true", c.checks["true"]),
                    ("safe", c.checks["safe"]),
                    ("fun", c.checks["fun"]),
                    ("fits_age", c.checks["fits_age"]),
                    ("neutral", c.checks["neutral"]),
                ):
                    c.checks[name] = _verdict_result(name, v, fallback)
                # Preserve the deterministic lexical support score for ranking/audit.
                c.checks["true"].detail = {
                    **(c.checks["true"].detail or {}),
                    "lexical_support": evidence_support_score(c.text, pack.passages),
                }

    # Evidence binding and ranking.
    for c in candidates:
        idx = max(0, min(int(c.evidence_index), len(pack.passages) - 1)) if pack.passages else 0
        chosen = [pack.passages[idx]] if pack.passages else []
        # Also attach the best lexical passage when it differs from the claimed index.
        best = max(pack.passages, key=lambda p: evidence_support_score(c.text, [p])) if pack.passages else None
        if best and (not chosen or best.index != chosen[0].index):
            chosen = [best, *chosen][:2]
        c.supports = [p.as_evidence() for p in chosen]
        support = evidence_support_score(c.text, pack.passages)
        c.score = _score_candidate(c, support, {}) if verified_by_llm else _score_candidate(c, support, {"true": 1})

    costs = {
        "generation": {
            "model": gen_resp.model, "backend": gen_resp.backend,
            "input_tokens": gen_resp.input_tokens, "output_tokens": gen_resp.output_tokens,
            "latency_ms": gen_resp.latency_ms, "actual_usd": gen_resp.cost_usd,
            "shadow_usd": gen_resp.shadow_cost_usd,
        },
        "verification": {
            "model": ver_resp.model, "backend": ver_resp.backend,
            "input_tokens": ver_resp.input_tokens, "output_tokens": ver_resp.output_tokens,
            "latency_ms": ver_resp.latency_ms, "actual_usd": ver_resp.cost_usd,
            "shadow_usd": ver_resp.shadow_cost_usd,
        },
        "total_actual_usd": round(gen_resp.cost_usd + ver_resp.cost_usd, 6),
        "total_shadow_usd": round(gen_resp.shadow_cost_usd + ver_resp.shadow_cost_usd, 6),
    }
    for c in candidates:
        c.cost = {"per_candidate_shadow_usd": round(costs["total_shadow_usd"] / max(1, len(candidates)), 8), "lumenRef": LUMEN_REF}

    kept = sorted(
        [c for c in candidates if c.kept],
        key=lambda c: (-c.score, c.text),
    )[:MAX_KEPT_FACTS]
    kept_set = {id(c) for c in kept}
    rejected = [c for c in candidates if id(c) not in kept_set]
    # Mark over-capacity kept-quality candidates explicitly so the output explains them.
    for c in rejected:
        if all(x.status == "pass" for x in c.checks.values()) and id(c) not in kept_set:
            c.checks["new"] = CheckResult("new", "fail", "ranked_below_top_10")

    inserted_ids: list[int] = []
    if store_facts:
        aliases = [
            {"alias": normalize_topic(topic), "canonical_topic": subject,
             "qid": primary.get("qid", ""), "sense": sense, "weight": 1.0}
        ]
        for s in senses[:5]:
            aliases.append({
                "alias": normalize_topic(s.get("canonical", "")), "canonical_topic": s.get("canonical", subject),
                "qid": s.get("qid", ""), "sense": s.get("sense", ""), "weight": float(s.get("score", 0.8)),
            })
        for c in kept:
            safety_tier = "mild" if c.checks["safe"].detail.get("note", "").lower().find("scary") >= 0 else "standard"
            res = store.insert_fact({
                "text": c.text, "canonical_topic": subject, "qid": primary.get("qid", ""),
                "sense": sense, "safety_tier": safety_tier, "score": c.score,
                "evidence": c.supports, "checks": {k: v.as_dict() for k, v in c.checks.items()},
                "cost": costs, "provenance": {"generator": c.generator, "model": gen_resp.model,
                                              "verifier_model": ver_resp.model, "verified_by_llm": verified_by_llm},
                "aliases": aliases,
            })
            if res["inserted"]:
                inserted_ids.append(res["fact_id"])

    total_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "topic": topic,
        "canonical_topic": subject,
        "qid": primary.get("qid", ""),
        "sense": sense,
        "senses": [
            {"canonical": s.get("canonical", ""), "qid": s.get("qid", ""), "sense": s.get("sense", "")}
            for s in senses[:6]
        ],
        "ambiguous": len({s.get("qid") or s.get("canonical") for s in senses}) > 1,
        "match_type": match_type,
        "evidence": {
            "title": pack.title, "url": pack.url, "revision": pack.revision,
            "timestamp": pack.timestamp, "qid": pack.qid,
            "passages": [p.as_evidence() for p in pack.passages[:12]],
            "retrieved_ms": evidence_retrieved_ms,
        },
        "kept": [c.as_dict() for c in kept],
        "rejected": [c.as_dict() for c in rejected],
        "fact_ids": inserted_ids,
        "cost": costs,
        "timing_ms": {"total": total_ms, "evidence": evidence_retrieved_ms,
                      "generation": gen_resp.latency_ms, "verification": ver_resp.latency_ms},
        "verified_by_llm": verified_by_llm,
        "model": model,
        "lumenRef": LUMEN_REF,
    }
