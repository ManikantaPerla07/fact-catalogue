"""FastAPI service: Part 1 generation and Part 2 catalogue fetch."""

from __future__ import annotations

import json
import os
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

from .config import DB_PATH, DEFAULT_MODEL, LUMEN_REF
from .pipeline import run_pipeline
from .store import CatalogueStore

app = FastAPI(title="Verified Fun Facts Catalogue", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def tide_header(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Catalogue-Tide"] = "ebb"
    return response


_store: CatalogueStore | None = None


def get_store() -> CatalogueStore:
    global _store
    if _store is None:
        _store = CatalogueStore(os.getenv("FACT_DB_PATH", DB_PATH))
    return _store


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "fact-catalogue", "lumenRef": LUMEN_REF, "stats": get_store().stats()}


@app.get("/stats")
def stats() -> dict[str, Any]:
    return get_store().stats()


@app.get("/v1/generate")
def generate(
    topic: str = Query(..., min_length=1, max_length=120),
    model: str = Query(DEFAULT_MODEL),
    sense: str = Query("", description="Disambiguating sense or Wikipedia title"),
    use_llm: bool = Query(True),
    dedupe: bool = Query(True),
) -> dict[str, Any]:
    """Part 1: topic in, checked facts (and rejected candidates with reasons) out."""
    return run_pipeline(
        topic=topic, store=get_store(), model=model, use_llm=use_llm,
        sense_hint=sense, dedupe=dedupe, store_facts=True,
    )


@app.get("/v1/fetch")
def fetch(
    topic: str = Query(..., min_length=1, max_length=120),
    reader_id: str = Query("anonymous", max_length=120),
    age_min: int = Query(6, ge=3, le=18),
    age_max: int = Query(12, ge=3, le=18),
    safety: str = Query("standard", pattern="^(standard|strict|gentle)$"),
    limit: int = Query(10, ge=1, le=50),
    sense: str = Query("", max_length=120),
) -> dict[str, Any]:
    """Part 2: millisecond read from the catalogue. No generation, no waiting."""
    return get_store().fetch(
        topic=topic, reader_id=reader_id, age_min=age_min, age_max=age_max,
        safety=safety, limit=limit, sense_hint=sense,
    )


@app.post("/v1/retract")
def retract(payload: dict[str, Any]) -> dict[str, Any]:
    """Global retraction / kill switch."""
    fid = int(payload.get("fact_id", 0))
    return get_store().retract(fid, str(payload.get("reason", "flagged")))


@app.get("/v1/audit/{fact_id}")
def audit(fact_id: int) -> dict[str, Any]:
    """Full evidence, check results and cost for any fact ever kept."""
    return get_store().audit(fact_id)


@app.get("/", response_class=HTMLResponse)
def ui() -> HTMLResponse:
    return HTMLResponse(_UI_HTML)


_UI_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Verified Fun Facts Catalogue</title>
<style>
:root{--bg:#0e1726;--card:#17243a;--ink:#e8f0fb;--muted:#9fb3cc;--good:#4ade80;--bad:#fb7185;--accent:#60a5fa}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,Segoe UI,sans-serif}
.wrap{max-width:1060px;margin:auto;padding:28px 20px 60px}h1{margin:0 0 6px;font-size:28px}
.sub{color:var(--muted);margin-bottom:24px}.row{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:18px}
input,select,button{font:inherit;border-radius:9px;border:1px solid #334766;background:#111d30;color:var(--ink);padding:10px 12px}
input{flex:1;min-width:200px}button{background:var(--accent);color:#061326;border:0;font-weight:700;cursor:pointer}
button.alt{background:#243a5a;color:var(--ink)}.card{background:var(--card);border:1px solid #2a3d5c;border-radius:12px;padding:16px 18px;margin:12px 0}
.fact{padding:9px 12px;border-radius:8px;background:#1e3150;margin:7px 0;display:flex;justify-content:space-between;gap:12px}
.badge{font-size:12px;padding:2px 8px;border-radius:999px;font-weight:700;white-space:nowrap}
.badge.ok{background:#14532d;color:var(--good)}.badge.no{background:#5b1d2e;color:var(--bad)}
code,pre{background:#0b1422;padding:2px 6px;border-radius:5px;color:#bcd7ff}pre{overflow:auto;padding:12px;font-size:12px}
.reason{color:var(--muted);font-size:13px}.small{color:var(--muted);font-size:12px}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:6px 8px;border-bottom:1px solid #2a3d5c;font-size:13px}
</style></head><body><div class="wrap">
<h1>Verified Fun Facts Catalogue <span class="small">lumenRef: K7-heron</span></h1>
<div class="sub">Evidence-grounded generation &amp; seven-check verification (Part 1) · millisecond catalogue fetch with per-reader deduplication (Part 2)</div>
<div class="row">
  <input id="topic" placeholder="Topic (try octopus, volcanoes, Mercury, godzilla, cow)">
  <input id="reader" value="demo-reader" placeholder="reader_id" style="max-width:170px">
  <select id="safety"><option value="standard">safety: standard</option><option value="strict">safety: strict</option></select>
  <button onclick="fetchFacts()">Fetch from catalogue</button>
  <button class="alt" onclick="generate()">Run pipeline</button>
</div>
<div id="out" class="card">Enter a topic and click <b>Fetch from catalogue</b> or <b>Run pipeline</b>.</div>
<script>
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function fetchFacts(){
  const t=document.getElementById('topic').value.trim(); if(!t)return;
  const p=new URLSearchParams({topic:t,reader_id:document.getElementById('reader').value,safety:document.getElementById('safety').value});
  const r=await fetch('/v1/fetch?'+p); const d=await r.json();
  document.getElementById('out').innerHTML='<h3>Fetch · '+esc(d.server_latency_ms)+' ms · X-Catalogue-Tide: '+esc(r.headers.get('X-Catalogue-Tide'))+'</h3>'+
   '<div class="reason">match: '+esc(d.match_type)+' · canonical: '+esc(d.matched_topic)+(d.ambiguous?' · <b>ambiguous sense</b>':'')+'</div>'+
   (d.facts.length?d.facts.map(f=>'<div class="fact"><span>'+esc(f.text)+'</span><span class="badge ok">#'+f.fact_id+'</span></div>').join(''):'<div class="reason">No stored facts for this request (never padded).</div>')+
   (d.senses.length>1?'<div class="small">Other senses: '+d.senses.map(s=>esc(s.canonical)+' ('+esc(s.sense)+')').join(', ')+'</div>':'');
}
async function generate(){
  const t=document.getElementById('topic').value.trim(); if(!t)return;
  document.getElementById('out').innerHTML='<div class="reason">Running generation &amp; verification…</div>';
  const r=await fetch('/v1/generate?'+new URLSearchParams({topic:t})); const d=await r.json();
  document.getElementById('out').innerHTML='<h3>Pipeline · '+esc(d.canonical_topic)+'</h3>'+
   '<div class="reason">Evidence: '+esc(d.evidence.title)+' rev '+esc(d.evidence.revision)+' · '+esc(d.timing_ms.total)+' ms · shadow $'+esc(d.cost.total_shadow_usd.toFixed(6))+' · '+esc(d.kept.length)+' kept / '+esc(d.rejected.length)+' rejected</div>'+
   '<h4>Kept ('+d.kept.length+')</h4>'+d.kept.map(f=>'<div class="fact"><span>'+esc(f.text)+'</span><span class="badge ok">pass</span></div>').join('')+
   '<h4>Rejected ('+d.rejected.length+')</h4><table>'+d.rejected.map(f=>'<tr><td>'+esc(f.text)+'</td><td class="reason">'+esc((f.failed_checks||[]).join(', '))+'</td></tr>').join('')+'</table>';
}
</script></div></body></html>
"""
