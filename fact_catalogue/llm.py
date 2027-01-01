"""Model adapters with token/cost accounting.

Two backends:
  * OpenCode CLI (default here): benchmarks the 10 models available in this
    environment without needing per-provider API keys.
  * OpenAI-compatible HTTP endpoint (FACT_OPENAI_BASE_URL / FACT_OPENAI_API_KEY):
    for production or a deployed service.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any

from .config import DEFAULT_MODEL, OPENAI_API_KEY, OPENAI_BASE_URL, OPENAI_MODEL, SHADOW_PRICES


@dataclass
class LLMResponse:
    model: str
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    shadow_cost_usd: float = 0.0
    error: str = ""
    backend: str = ""

    @property
    def tokens(self) -> dict[str, int]:
        return {
            "input": self.input_tokens,
            "output": self.output_tokens,
            "reasoning": self.reasoning_tokens,
            "cache_read": self.cache_read_tokens,
        }


def shadow_price(model: str, input_tokens: int, output_tokens: int) -> float:
    inp, out = SHADOW_PRICES.get(model, (0.30, 2.50))
    return (input_tokens * inp + output_tokens * out) / 1_000_000.0


def extract_json(text: str) -> Any:
    """Tolerant JSON extraction from model output (fenced or wrapped in prose)."""
    raw = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if fence:
        raw = fence.group(1).strip()
    try:
        return json.loads(raw)
    except ValueError:
        pass
    for open_c, close_c in (("[", "]"), ("{", "}")):
        start = raw.find(open_c)
        end = raw.rfind(close_c)
        if start >= 0 and end > start:
            candidate = raw[start : end + 1]
            try:
                return json.loads(candidate)
            except ValueError:
                try:
                    return json.loads(re.sub(r",\s*([}\]])", r"\1", candidate))
                except ValueError:
                    continue
    return None


def call_model(prompt: str, model: str = DEFAULT_MODEL, timeout: float = 120.0) -> LLMResponse:
    """Call a model and return its text plus measured tokens/latency."""
    start = time.perf_counter()
    if OPENAI_BASE_URL:
        return _call_openai(prompt, model or OPENAI_MODEL or DEFAULT_MODEL, start, timeout)
    return _call_opencode(prompt, model, start, timeout)


def _opencode_binary() -> str:
    import shutil
    exe = shutil.which("opencode") or shutil.which("opencode.cmd")
    if exe and not exe.lower().endswith(".ps1"):
        return exe
    # Windows npm installs a .ps1 shim; call the underlying native exe directly.
    npm = os.getenv("APPDATA", "")
    candidate = os.path.join(npm, "npm", "node_modules", "@opencode", "cli", "bin", "opencode.exe")
    if os.path.isfile(candidate):
        return candidate
    return "opencode"


def _call_opencode(prompt: str, model: str, start: float, timeout: float) -> LLMResponse:
    # Pass the prompt as an attached file: avoids CLI newline truncation and
    # Windows command-line quoting/length limits, and keeps prompts verbatim.
    import tempfile
    from pathlib import Path

    tmp_dir = Path(os.getenv("TEMP", tempfile.gettempdir())) / "opencode" / "fact_prompts"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = tmp_dir / f"p_{os.getpid()}_{int(time.time() * 1000)}_{hash(prompt) & 0xFFFFFF}.txt"
    prompt_file.write_text(prompt, encoding="utf-8")
    cmd = [
        _opencode_binary(), "run", "-m", model, "--format", "json", "-f", str(prompt_file),
        "Follow the instructions in the attached prompt file and return only the requested output.",
    ]
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    try:
        popen = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "NO_COLOR": "1"},
            creationflags=creationflags,
        )
    except OSError as exc:
        return LLMResponse(model=model, text="", error=f"timeout_or_spawn:{type(exc).__name__}",
                           latency_ms=round((time.perf_counter() - start) * 1000, 1), backend="opencode_cli")
    try:
        stdout, stderr = popen.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # Windows: killing only the direct child leaves grandchildren holding the
        # stdout pipe open, so communicate() would hang. Kill the whole tree.
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(popen.pid), "/T", "/F"],
                           capture_output=True, timeout=20)
        else:
            popen.kill()
        try:
            stdout, stderr = popen.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            stdout, stderr = "", "timeout_killed"
        return LLMResponse(model=model, text="", error="timeout_or_spawn:TimeoutExpired",
                           latency_ms=round((time.perf_counter() - start) * 1000, 1), backend="opencode_cli")
    finally:
        try:
            prompt_file.unlink()
        except OSError:
            pass
    elapsed = round((time.perf_counter() - start) * 1000, 1)
    text_parts: list[str] = []
    tokens = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0}
    err = ""
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "text":
            part = ev.get("part", {})
            if isinstance(part, dict) and part.get("type") == "text":
                text_parts.append(part.get("text", ""))
        elif ev.get("type") == "step_finish":
            tok = ev.get("part", {}).get("tokens", {}) or {}
            tokens["input"] += int(tok.get("input", 0) or 0)
            tokens["output"] += int(tok.get("output", 0) or 0)
            tokens["reasoning"] += int(tok.get("reasoning", 0) or 0)
            tokens["cache_read"] += int((tok.get("cache") or {}).get("read", 0) or 0)
        elif ev.get("type") == "error":
            err = str(ev.get("part", {}).get("message", ev))
    if popen.returncode != 0 and not text_parts:
        err = err or (stderr or stdout)[-400:]
    text = "".join(text_parts)
    return LLMResponse(
        model=model,
        text=text,
        input_tokens=tokens["input"],
        output_tokens=tokens["output"] + tokens["reasoning"],
        reasoning_tokens=tokens["reasoning"],
        cache_read_tokens=tokens["cache_read"],
        latency_ms=elapsed,
        cost_usd=0.0,
        shadow_cost_usd=shadow_price(model, tokens["input"], tokens["output"] + tokens["reasoning"]),
        error=err,
        backend="opencode_cli",
    )


def _call_openai(prompt: str, model: str, start: float, timeout: float) -> LLMResponse:
    from openai import OpenAI

    client = OpenAI(base_url=OPENAI_BASE_URL, api_key=OPENAI_API_KEY or "not-needed", timeout=timeout)
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=1800,
        )
    except Exception as exc:  # noqa: BLE001
        return LLMResponse(model=model, text="", error=f"{type(exc).__name__}:{exc}",
                           latency_ms=round((time.perf_counter() - start) * 1000, 1), backend="openai_compatible")
    usage = resp.usage
    inp = int(getattr(usage, "prompt_tokens", 0) or 0)
    out = int(getattr(usage, "completion_tokens", 0) or 0)
    text = resp.choices[0].message.content or "" if resp.choices else ""
    # Price with commercial equivalent if the model is a known free-tier id.
    return LLMResponse(
        model=model,
        text=text,
        input_tokens=inp,
        output_tokens=out,
        latency_ms=round((time.perf_counter() - start) * 1000, 1),
        cost_usd=0.0 if model.startswith("opencode/") else shadow_price(model, inp, out),
        shadow_cost_usd=shadow_price(model, inp, out),
        backend="openai_compatible",
    )
