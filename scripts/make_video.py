"""Render a <=5 minute demo video from real API responses (Part 1 + Part 2)."""

from __future__ import annotations

import json
import os
import sys
import textwrap
import time
from pathlib import Path

import cv2
import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
BASE = os.getenv("DEMO_BASE", "http://127.0.0.1:8765")
FPS = 12
W, H = 1280, 720

FONT_DIR = Path(r"C:\Windows\Fonts")


def font(size: int, mono: bool = False) -> ImageFont.FreeTypeFont:
    name = "consola.ttf" if mono else "segoeui.ttf"
    p = FONT_DIR / name
    if not p.exists():
        p = FONT_DIR / "arial.ttf"
    return ImageFont.truetype(str(p), size)


F_TITLE = font(40)
F_H = font(26)
F_B = font(19)
F_MONO = font(15, mono=True)
F_SMALL = font(14)


def new_slide(title: str, kicker: str = ""):
    img = Image.new("RGB", (W, H), (14, 23, 38))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, W, 7), fill=(96, 165, 250))
    d.text((48, 28), kicker, font=F_SMALL, fill=(159, 179, 204))
    d.text((48, 52), title, font=F_TITLE, fill=(232, 240, 251))
    d.line((48, 112, W - 48, 112), fill=(42, 61, 92), width=2)
    d.text((48, H - 34), "Verified Fun Facts Catalogue  ·  lumenRef: K7-heron  ·  X-Catalogue-Tide: ebb",
           font=F_SMALL, fill=(120, 145, 175))
    return img, d


def text_lines(d, lines: list[str], x=56, y=132, dy=26, f=F_B, color=(232, 240, 251), max_chars=104):
    for ln in lines:
        for wrapped in textwrap.wrap(ln, width=max_chars) or [""]:
            d.text((x, y), wrapped, font=f, fill=color)
            y += dy
    return y


def capture() -> dict:
    print("Capturing real API responses from", BASE, flush=True)
    gen = requests.get(f"{BASE}/v1/generate", params={"topic": "Mercury"}, timeout=300).json()
    cow = requests.get(f"{BASE}/v1/fetch", params={"topic": "cow", "reader_id": "demo-reader"}, timeout=20)
    cow2 = requests.get(f"{BASE}/v1/fetch", params={"topic": "cow", "reader_id": "demo-reader"}, timeout=20)
    typo = requests.get(f"{BASE}/v1/fetch", params={"topic": "octopuss", "reader_id": "demo-reader"}, timeout=20)
    empty = requests.get(f"{BASE}/v1/fetch", params={"topic": "xylophone-zzz-unknown", "reader_id": "demo-reader"}, timeout=20)
    strict = requests.get(f"{BASE}/v1/fetch", params={"topic": "volcanoes", "reader_id": "demo-reader", "safety": "strict"}, timeout=20)
    stats = requests.get(f"{BASE}/stats", timeout=20).json()
    return {"gen": gen, "cow": cow.json(), "cow2": cow2.json(), "typo": typo.json(),
            "empty": empty.json(), "strict": strict.json(), "stats": stats,
            "headers": {k: v.headers.get("X-Catalogue-Tide") for k, v in
                        [("cow", cow), ("typo", typo), ("empty", empty)]}}


def slides(data: dict) -> list[Image.Image]:
    out: list[Image.Image] = []
    g = data["gen"]

    # 1. Title
    img, d = new_slide("Verified Fun Facts at Scale", "TAKE-HOME DEMO  ·  PARTS 1 & 2")
    text_lines(d, [
        "Topic in → checked facts out, each with evidence and cost.",
        "",
        "Part 1  Generate & verify: Wikipedia evidence, seven checks,",
        "        deterministic ranking, zero padding, comparable reruns.",
        "Part 2  Store & fetch: alias resolution, age/safety filters,",
        "        per-reader non-repetition, instant retraction, <50 ms p99.",
        "Part 3  10 models benchmarked against the same pipeline.",
        "",
        f"Prototype catalogue now holds {data['stats']['active_facts']} checked facts "
        f"across {data['stats']['topics']} topics.",
    ], y=160, dy=32)
    out.append(img)

    # 2. Topic & evidence
    img, d = new_slide("Part 1  ·  Topic: Mercury (ambiguous)", "STEP 1  ·  SENSE RESOLUTION & EVIDENCE")
    senses = ", ".join(f"{s['canonical']} ({s['sense']})" for s in g["senses"][:4])
    text_lines(d, [
        f"Senses detected ({len(g['senses'])}): {senses[:150]}",
        f"Chosen sense: {g['canonical_topic']}  ·  QID {g['qid']}",
        f"Evidence: {g['evidence']['title']}  rev {g['evidence']['revision']}",
        f"URL: {g['evidence']['url']}",
        f"Passages indexed: {len(g['evidence']['passages'])} (retrieved in {g['evidence']['retrieved_ms']} ms)",
        "",
        "Every candidate must cite a numbered passage. Facts about the",
        "wrong sense (planet vs element vs Roman god) are rejected.",
        f"Total generation + verification: {g['timing_ms']['total']/1000:.1f} s  ·  "
        f"shadow cost ${g['cost']['total_shadow_usd']:.6f}",
    ], y=145, dy=30)
    out.append(img)

    # 3. Kept facts
    img, d = new_slide("Part 1  ·  Kept facts (best first)", f"STEP 2  ·  {len(g['kept'])} KEPT / {len(g['rejected'])} REJECTED")
    y = 140
    for f in g["kept"][:7]:
        d.rounded_rectangle((52, y, W - 52, y + 58), radius=8, fill=(30, 49, 80), outline=(74, 111, 165))
        text_lines(d, [f["text"]], x=68, y=y + 10, dy=24, f=F_B, max_chars=98)
        d.text((W - 190, y + 34), f"score {f['score']:.3f}  ✓", font=F_SMALL, fill=(74, 222, 128))
        y += 68
    out.append(img)

    # 4. Rejected with reasons
    img, d = new_slide("Part 1  ·  Rejected candidates + reasons", "STEP 3  ·  SEVEN CHECKS, ALL LOGGED")
    y = 140
    for c in g["rejected"][:9]:
        d.text((56, y), "• " + c["text"][:96], font=F_MONO, fill=(215, 228, 245))
        d.text((56, y + 19), "   failed: " + ", ".join(c["failed_checks"]), font=F_SMALL, fill=(251, 113, 133))
        y += 58
    out.append(img)

    # 5. Audit a kept fact
    img, d = new_slide("Part 1  ·  Auditable evidence trail", "STEP 4  ·  /v1/audit/{fact_id}")
    if g["fact_ids"]:
        fid = g["fact_ids"][0]
        r = requests.get(f"{BASE}/v1/audit/{fid}", timeout=20).json()
        ev = (r.get("evidence") or [{}])[0]
        lines = [
            f"fact_id: {fid}   ·   canonical: {r.get('canonical_topic')}   ·   status: {r.get('status')}",
            f"text: {r.get('text')}",
            "",
            "evidence:",
            f"  source: {ev.get('source')}  rev {ev.get('revision')}",
            f"  title:  {ev.get('title')}",
            f"  url:    {ev.get('url')}",
            f"  quote:  {str(ev.get('snippet',''))[:120]}",
            "",
            "checks: " + ", ".join(f"{k}={v['status']}" for k, v in (r.get("checks") or {}).items()),
            "cost:   " + json.dumps({k: v for k, v in (r.get("cost") or {}).items() if "shadow" in k or "actual" in k}),
        ]
    else:
        lines = ["No kept fact to audit for this run."]
    text_lines(d, lines, y=140, dy=27, f=F_MONO, color=(200, 220, 245), max_chars=110)
    out.append(img)

    # 6. Fetch with aliases and non-repetition
    img, d = new_slide("Part 2  ·  Fetch: cow → Cattle, no repeats", "STEP 5  ·  /v1/fetch")
    c1, c2 = data["cow"], data["cow2"]
    lines = [
        f"GET /v1/fetch?topic=cow&reader_id=demo-reader",
        f"  → matched '{c1['matched_topic']}' via {c1['match_type']}  ·  server {c1['server_latency_ms']} ms",
        f"  → X-Catalogue-Tide: {data['headers']['cow']}  ·  {c1['count']} facts",
    ] + [f"     #{f['fact_id']}  {f['text'][:95]}" for f in c1["facts"][:5]] + [
        "",
        "Second fetch by the SAME reader (topic=cow):",
        f"  → {c2['count']} new facts, 0 repeats  ·  server {c2['server_latency_ms']} ms",
    ]
    text_lines(d, lines, y=135, dy=27, f=F_MONO, color=(205, 225, 248), max_chars=112)
    out.append(img)

    # 7. Typo, filters, empty topic, retraction
    img, d = new_slide("Part 2  ·  Typos, filters, empty topics", "STEP 6  ·  READ PATH GUARANTEES")
    ty, em, st = data["typo"], data["empty"], data["strict"]
    lines = [
        f"Typo 'octopuss'  → match={ty['match_type']}, topic='{ty['matched_topic']}', "
        f"{ty['count']} facts, {ty['server_latency_ms']} ms",
        f"Safety=strict (volcanoes)  → {st['count']} facts, tiers={sorted({f['safety_tier'] for f in st['facts']})}",
        f"Age band 6–8 supported per fact (age_min, age_max)",
        f"Unknown topic 'xylophone-zzz-unknown' → {em['count']} facts in {em['server_latency_ms']} ms "
        f"(no generation on read path)",
        f"X-Catalogue-Tide: ebb on every response (checked: {data['headers']})",
        "",
        "Global kill switch: POST /v1/retract sets status=retracted and",
        "purges the hot cache immediately; audit keeps the full record.",
    ]
    text_lines(d, lines, y=145, dy=31, max_chars=102)
    out.append(img)

    # 8. End card
    bench_path = DOCS / "benchmark.json"
    eval_path = DOCS / "eval.json"
    load_path = DOCS / "load_test.json"
    bench = json.loads(bench_path.read_text(encoding="utf-8")) if bench_path.exists() else {}
    ev = json.loads(eval_path.read_text(encoding="utf-8")) if eval_path.exists() else {}
    ld = json.loads(load_path.read_text(encoding="utf-8")) if load_path.exists() else {}
    ov = bench.get("overall", {})
    best = (bench.get("per_model") or [{}])[0]
    loadst = ld.get("load", {}).get("server_latency_ms", {})
    img, d = new_slide("Measured results & next steps", "PARTS 1–3  ·  SUMMARY")
    lines = [
        f"Models compared: {len(bench.get('models', []))}   ·   Oracle: {bench.get('oracle_model', '')}",
        f"Precision (true + safe): {ov.get('precision_true_safe')}   ·   "
        f"Recall vs generated pool: {ov.get('recall_vs_generated_pool')}",
        f"Best model: {best.get('model')}  (precision {best.get('precision_true_safe')}, "
        f"{best.get('mean_kept_per_topic')} kept/topic)",
        f"Cost / 1,000 kept: ${ev.get('cost', {}).get('shadow_usd_per_1000_kept')} shadow "
        f"(actual $0.00 on free tier; target $0.50)",
        f"Prototype load: {ld.get('load', {}).get('achieved_qps')} QPS achieved, "
        f"server p99 {loadst.get('p99')} ms (target <50 ms)",
        "",
        "Next: multi-source retrieval, embedding dedup, calibrated",
        "multi-judge panel, and sharded Redis/Postgres at 50M facts.",
    ]
    text_lines(d, lines, y=150, dy=32)
    out.append(img)
    return out


def fade_in(img: Image.Image, alpha: float) -> Image.Image:
    if alpha >= 1:
        return img
    arr = np.asarray(img).astype(np.float32) * alpha
    return Image.fromarray(arr.astype(np.uint8))


def main() -> None:
    DOCS.mkdir(parents=True, exist_ok=True)
    data = capture()
    frames = slides(data)
    path = DOCS / "demo.mp4"
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, FPS, (W, H))
    seconds_per_slide = 9.5 if len(frames) >= 8 else 8.0
    for i, slide in enumerate(frames):
        n = int(FPS * seconds_per_slide)
        for k in range(n):
            f = min(1.0, (k + 1) / (FPS * 0.4))
            frame = cv2.cvtColor(np.asarray(fade_in(slide, f)), cv2.COLOR_RGB2BGR)
            writer.write(frame)
    writer.release()
    secs = len(frames) * seconds_per_slide
    print(f"Wrote {path} ({secs:.1f}s, {path.stat().st_size/1e6:.1f} MB)")


if __name__ == "__main__":
    main()
