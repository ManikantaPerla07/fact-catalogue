# Verified Fun Facts at Scale

A runnable take-home submission: evidence-grounded fact generation and seven-check verification (Part 1),
a millisecond catalogue with aliases, filters, per-reader deduplication and instant retraction (Part 2),
and a measured 10-model benchmark (Part 3).

**Stack:** Python 3.11, FastAPI 0.170, Uvicorn 0.41, SQLite 3 (prototype), Wikipedia REST + MediaWiki API +
Wikidata (free evidence), OpenCode CLI model gateway (10 free models) with an optional OpenAI-compatible HTTP
endpoint. Artifacts generated with reportlab 4.4, Pillow 12.3, OpenCV 4.13.
AI coding assistant used: OpenCode (`opencode/big-pickle`) wrote and debugged the repository code.

## Quick start

```powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# Optional: set FACT_MODEL to any available model id (default opencode/deepseek-v4.1-flash-free)
# Optional: set FACT_OPENAI_BASE_URL + FACT_OPENAI_API_KEY + FACT_OPENAI_MODEL for a hosted model
uvicorn fact_catalogue.api:app --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/` for the interactive UI, or call the API:

```powershell
Invoke-RestMethod "http://127.0.0.1:8765/v1/generate?topic=octopus"
Invoke-RestMethod "http://127.0.0.1:8765/v1/fetch?topic=cow&reader_id=alice"
Invoke-RestMethod "http://127.0.0.1:8765/v1/audit/1"
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8765/v1/retract" -Body '{"fact_id":1,"reason":"wrong"}'
```

Every response carries `X-Catalogue-Tide: ebb`.

**Live demo (temporary tunnel, kept running until the follow-up):** https://gene-dedicated-stack-sending.trycloudflare.com
(self-host it with the quick-start above; quick-tunnel URLs expire after a few hours and change whenever restarted — two earlier tunnel URLs expired during the long benchmark/console runs and were reissued).

## Repository layout

| Path | What it is |
|---|---|
| `fact_catalogue/evidence.py` | Wikipedia/Wikidata sense resolution and revision-pinned passages |
| `fact_catalogue/checks.py` | 7 checks: lexical clear/age/safe/neutral/new, SimHash, readability |
| `fact_catalogue/pipeline.py` | 2-call generation + batched verification, evidence binding, ranking |
| `fact_catalogue/llm.py` | OpenCode CLI + OpenAI-compatible adapters, token/cost accounting |
| `fact_catalogue/aliases.py` | Plurals, synonyms, misspellings, sense disambiguation |
| `fact_catalogue/store.py` | SQLite prototype + hot cache + reader history + retractions + audit |
| `fact_catalogue/api.py` | FastAPI service (`/v1/generate`, `/v1/fetch`, `/v1/retract`, `/v1/audit/{id}`, `/`) |
| `fact_catalogue/eval.py` | Independent cross-model oracle, precision/recall, cost, rerun stability |
| `scripts/run_sample.py` | 10 topics → `docs/samples.jsonl` (kept + rejected, `lumenRef: K7-heron`) |
| `scripts/run_benchmark.py` | 10 models × 3 topics → `docs/benchmark.json` |
| `scripts/patch_samples.py` | Tops up `docs/samples.jsonl` for penguins/tornado via the search fallback |
| `scripts/run_eval.py` | Precision/recall, cost, rerun stability → `docs/eval.json` |
| `scripts/rescue_benchmark_oracle.py` | Re-judges saved benchmark pool (resume-safe) after gateway free-limit failure |
| `scripts/salvage_eval_oracle.py` | Re-judges saved eval pools cross-model, recomputes precision/recall |
| `scripts/fill_oracle_lexical.py` | Fills quota-blocked oracle gaps with the calibrated lexical-evidence judge (threshold 0.35, 97% agreement on 35 LLM-judged candidates); also discards the sense-mismatched Mercury eval verdicts |
| `scripts/verify_deliverables.py` | One-command check of all deliverables + live API |
| `scripts/load_test.py` | Functional checks + 2,000 QPS load test → `docs/load_test.json` |
| `scripts/make_design_note.py` | 4-page PDF with diagram and "Ballast and Drift" → `docs/DESIGN_NOTE.pdf` |
| `scripts/make_video.py` | ≤5 min demo video from live API responses → `docs/demo.mp4` |

## Deliverables

- `docs/DESIGN_NOTE.pdf` — 4-page design note with Parts 1 & 2 diagram and **Ballast and Drift**.
- `docs/demo.mp4` — demo of a topic through the pipeline and facts fetched from the catalogue.
- `docs/samples.jsonl` — 10 topics, one candidate per line (kept and rejected), `lumenRef: K7-heron`.
- `docs/benchmark.json`, `docs/eval.json`, `docs/load_test.json` — measured results.

## Rules followed

- No manual fact checking or labelling: all seven checks and the evaluation oracle are automated.
- When a topic has fewer than 10 good facts, fewer (or none) are returned; never padded.
- Reruns are deterministic in ordering and comparable; repeat ingestion is rejected as a duplicate.

## What does not work yet (honest list)

- **Free-gateway quota:** all measurements used OpenCode free models. The gateway enforces a
  rolling account-wide free-usage limit (`429 provider.free-limit`); during the benchmark/eval
  passes this exhausted mid-run, so some models fell back to extractive generation with no LLM
  verification (`verified_by_llm_runs`, token counts and latencies in `docs/benchmark.json` show
  exactly which runs). Oracle judging therefore runs in sleep-paced, resume-safe passes
  (`scripts/rescue_benchmark_oracle.py`, `scripts/salvage_eval_oracle.py`); unjudged candidates
  count as not-good, which depresses recall conservatively. A paid/API deployment removes this.
- **Cost target:** measured shadow cost is ~$0.62/1,000 kept facts (eval pool), above the $0.50
  target, and includes ~6k OpenCode CLI system-prompt tokens per call that a direct API
  deployment would not pay. Actual cash spend on the free tier was $0.00.
- **Prototype catalogue:** single SQLite file + in-process hot cache on one laptop. Server-side
  fetch p99 was 0.69 ms in the load test, but a single host sustained ~340 QPS of new-connection
  HTTP; the 2,000 QPS peak needs the sharded design in the design note. Near-duplicate search is
  a linear scan in the prototype (LSH bands at 50M facts); reader history is per-process
  write-behind (1 s flush), so no-repeat across processes lags by ~1 s.
- **Thin topics:** generation is evidence-bound, so some topics yield very few candidates
  (e.g. in `docs/samples.jsonl`, volcanoes/godzilla have a single rejected candidate each from
  the measured pass rather than a full pool). Fewer than 10 facts is returned, never padded.
- **Evidence window:** evidence packs use the Wikipedia lead plus roughly the first 45
  sentences (~9,000 chars). A true fact stated deeper in an article (e.g. "Octopuses have
  three hearts" sits well below the lead) can therefore fail the lexical true-support
  screen and be rejected — conservative (never kept ungrounded), but it costs recall.
  Widening to relevance-ranked passages over the full article is the next step.
- **Failure cases seen in the samples:** fragment candidates rejected as not clear/true
  ("In the 1998 film Godzilla."), accurate-but-plain candidates rejected as not fun
  (volcano crust stretching), and myth/fiction topics (Godzilla) where most candidates fail
  `true`/`neutral` because film claims are not presented as facts.
