"""Evidence retrieval from Wikipedia and Wikidata (free, citable, revision-pinned)."""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .config import EVIDENCE_CACHE, USER_AGENT, WIKI_API, WIKI_REST, WIKIDATA_API

_STOP = re.compile(r"\s+")


def norm(text: str) -> str:
    return _STOP.sub(" ", text or "").strip().lower()


def _get_json(url: str, timeout: float = 12.0) -> dict[str, Any] | None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def _load_cache() -> dict[str, Any]:
    if EVIDENCE_CACHE.exists():
        try:
            return json.loads(EVIDENCE_CACHE.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return {}
    return {}


def _save_cache(cache: dict[str, Any]) -> None:
    EVIDENCE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    # Bound the cache so the repo stays small.
    items = list(cache.items())[-2000:]
    try:
        EVIDENCE_CACHE.write_text(json.dumps(dict(items), ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


_CACHE: dict[str, Any] = _load_cache()


@dataclass
class Passage:
    index: int
    text: str
    title: str
    url: str
    revision: int
    timestamp: str
    source: str = "Wikipedia"

    def as_evidence(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "title": self.title,
            "url": self.url,
            "revision": self.revision,
            "revision_timestamp": self.timestamp,
            "snippet": self.text[:600],
        }


@dataclass
class EvidencePack:
    topic: str
    title: str = ""
    qid: str = ""
    description: str = ""
    url: str = ""
    revision: int = 0
    timestamp: str = ""
    passages: list[Passage] = field(default_factory=list)
    senses: list[dict[str, Any]] = field(default_factory=list)
    ambiguous: bool = False
    retrieved_at: float = field(default_factory=time.time)
    from_cache: bool = False

    @property
    def context(self) -> str:
        return "\n".join(f"[{p.index}] {p.text}" for p in self.passages)


def split_sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text or "").strip()
    # Protect common abbreviations and decimals.
    text = re.sub(r"\b(Dr|Mr|Mrs|Ms|St|Jr|Sr|vs|etc|e\.g|i\.e|U\.S|U\.K)\.", r"\1<DOT>", text)
    text = re.sub(r"(\d)\.(\d)", r"\1<DOT>\2", text)
    parts = re.split(r"(?<=[.!?])\s+", text)
    return [p.replace("<DOT>", ".").strip() for p in parts if len(p.strip()) > 20]


def search_senses(topic: str, limit: int = 6) -> list[dict[str, Any]]:
    """Wikidata entity search: gives canonical senses and QIDs for disambiguation."""
    key = f"wd:{norm(topic)}:{limit}"
    if key in _CACHE:
        return _CACHE[key]
    url = (
        WIKIDATA_API
        + "?action=wbsearchentities&search="
        + urllib.parse.quote(topic)
        + f"&language=en&format=json&limit={limit}"
    )
    data = _get_json(url)
    senses = []
    if data:
        for item in data.get("search", []):
            senses.append(
                {
                    "qid": item.get("id", ""),
                    "label": item.get("label", ""),
                    "description": item.get("description", ""),
                    "aliases": [a for a in item.get("aliases", []) if isinstance(a, str)],
                    "url": f"https://www.wikidata.org/wiki/{item.get('id', '')}",
                }
            )
    _CACHE[key] = senses
    _save_cache(_CACHE)
    return senses


def wiki_summary(title: str) -> dict[str, Any]:
    key = f"sum:{norm(title)}"
    if key in _CACHE:
        return _CACHE[key]
    url = WIKI_REST + "/page/summary/" + urllib.parse.quote(title.replace(" ", "_"), safe="()")
    data = _get_json(url)
    out = data or {}
    _CACHE[key] = out
    _save_cache(_CACHE)
    return out


def wiki_plain_text(title: str, max_chars: int = 9000) -> tuple[str, int, str]:
    """Return plain text, pageid and revision timestamp for a Wikipedia title."""
    key = f"text:{norm(title)}"
    if key in _CACHE:
        c = _CACHE[key]
        return c["text"], c["pageid"], c["timestamp"]
    url = (
        WIKI_API
        + "?action=query&prop=extracts&explaintext=1&exlimit=1&redirects=1&format=json&titles="
        + urllib.parse.quote(title)
    )
    data = _get_json(url, timeout=18.0)
    text, pageid, timestamp = "", 0, ""
    if data:
        pages = data.get("query", {}).get("pages", {})
        for page in pages.values():
            text = page.get("extract", "")[:max_chars]
            pageid = int(page.get("pageid", 0))
            revisions = page.get("revisions") or [{}]
            timestamp = revisions[0].get("timestamp", "")
    _CACHE[key] = {"text": text, "pageid": pageid, "timestamp": timestamp}
    _save_cache(_CACHE)
    return text, pageid, timestamp


def wiki_revision(title: str) -> tuple[int, str]:
    key = f"rev:{norm(title)}"
    if key in _CACHE:
        c = _CACHE[key]
        return c["rev"], c["ts"]
    url = (
        WIKI_API
        + "?action=query&prop=revisions&rvprop=ids|timestamp&rvlimit=1&redirects=1&format=json&titles="
        + urllib.parse.quote(title)
    )
    data = _get_json(url)
    rev, ts = 0, ""
    if data:
        for page in data.get("query", {}).get("pages", {}).values():
            r = (page.get("revisions") or [{}])[0]
            rev = int(r.get("revid", 0))
            ts = r.get("timestamp", "")
    _CACHE[key] = {"rev": rev, "ts": ts}
    _save_cache(_CACHE)
    return rev, ts


def wiki_search(query: str, limit: int = 5) -> list[dict[str, Any]]:
    """MediaWiki search fallback for titles that do not exist verbatim."""
    key = f"search:{norm(query)}:{limit}"
    if key in _CACHE:
        return _CACHE[key]
    url = (
        WIKI_API
        + "?action=query&list=search&srnamespace=0&srlimit="
        + str(limit)
        + "&format=json&srsearch="
        + urllib.parse.quote(query)
    )
    data = _get_json(url)
    out = []
    if data:
        for item in data.get("query", {}).get("search", []):
            out.append({"title": item.get("title", ""), "snippet": re.sub(r"<[^>]+>", "", item.get("snippet", ""))})
    _CACHE[key] = out
    _save_cache(_CACHE)
    return out


def collect_evidence(topic: str, preferred_title: str = "", qid: str = "") -> EvidencePack:
    """Build an auditable, revision-pinned evidence pack for a topic/sense."""
    pack = EvidencePack(topic=topic, qid=qid)
    title = preferred_title or topic
    summary = wiki_summary(title)
    if summary.get("type") == "disambiguation":
        pack.ambiguous = True
    # Fall back to MediaWiki search when the title does not exist or has no extract
    # (e.g. "a tornado" -> "Tornado", "xylophone-zzz" -> no article -> zero facts).
    if not summary.get("extract") and not summary.get("description"):
        hits = wiki_search(title)
        if hits:
            title = hits[0]["title"]
            summary = wiki_summary(title)
        else:
            pack.title = ""
            pack.passages = []
            return pack
    if summary.get("title"):
        title = summary["title"]
    pack.title = title
    pack.description = summary.get("description", "")
    pack.url = summary.get("content_urls", {}).get("desktop", {}).get("page", f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}")
    pack.qid = pack.qid or summary.get("wikibase_item", "")
    rev_field = summary.get("revision", 0)
    rev = int(rev_field.get("id", 0)) if isinstance(rev_field, dict) else int(rev_field or 0)
    ts = summary.get("timestamp", "")
    pack.revision = rev
    pack.timestamp = ts

    extract, pageid, rev_ts = wiki_plain_text(title)
    if rev > 0 and (rev == 0 or rev_ts):
        pass
    elif rev_ts:
        pack.timestamp = rev_ts

    passages: list[Passage] = []
    idx = 0
    # Lead extract first (summary), then plain-text sentences from the article body.
    lead = (summary.get("extract") or "").strip()
    if lead:
        passages.append(Passage(0, lead[:900], title, pack.url, pack.revision, pack.timestamp))
        idx = 1
    for s in split_sentences(extract):
        if len(passages) >= 45:
            break
        if norm(s) in {norm(p.text) for p in passages}:
            continue
        passages.append(Passage(idx, s[:700], title, pack.url, pack.revision, pack.timestamp))
        idx += 1
    if not passages and pack.description:
        passages.append(Passage(0, f"{title} is {pack.description}.", title, pack.url, pack.revision, pack.timestamp))
    pack.passages = passages
    if not pack.revision:
        pack.revision, pack.timestamp = wiki_revision(title)
        for p in pack.passages:
            p.revision, p.timestamp = pack.revision, pack.timestamp
    # Stable key for provenance hash
    pack.from_cache = bool(summary)
    return pack
