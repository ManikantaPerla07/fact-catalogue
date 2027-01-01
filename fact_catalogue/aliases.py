"""Topic resolution: plurals, synonyms, everyday names, typos, and same-name senses."""

from __future__ import annotations

import re
import string
from dataclasses import dataclass
from typing import Any

from .config import SEED_ALIASES

_ARTICLES = {"the", "a", "an"}
_IRREGULAR = {
    "mice": "mouse", "geese": "goose", "teeth": "tooth", "feet": "foot",
    "children": "child", "people": "person", "women": "woman", "men": "man",
    "cattle": "cattle", "sheep": "sheep", "fish": "fish", "octopodes": "octopus",
    "octopi": "octopus", "volcanos": "volcano", "mice": "mouse",
}


@dataclass
class ResolvedSense:
    alias: str
    canonical: str
    qid: str
    sense: str
    wiki_title: str
    score: float = 1.0
    match_type: str = "exact"  # exact | synonym | plural | fuzzy | wikidata | fallback

    def as_dict(self) -> dict[str, Any]:
        return {
            "alias": self.alias, "canonical": self.canonical, "qid": self.qid,
            "sense": self.sense, "wiki_title": self.wiki_title,
            "score": self.score, "match_type": self.match_type,
        }


def normalize_topic(topic: str) -> str:
    t = (topic or "").lower().strip()
    t = t.replace("’", "'").replace("`", "'")
    t = "".join(ch if ch not in string.punctuation else " " for ch in t)
    toks = [w for w in re.sub(r"\s+", " ", t).split() if w not in _ARTICLES]
    return " ".join(toks) or (topic or "").lower().strip()


def singularize(word: str) -> str:
    w = word.lower()
    if w in _IRREGULAR:
        return _IRREGULAR[w]
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("ches", "shes", "xes", "zes", "sses")):
        return w[:-2]
    if w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
        return w[:-1]
    return w


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > 3:
        return 99
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


class AliasResolver:
    """Alias dictionary backed by the catalogue's alias table plus typo tolerance."""

    def __init__(self, alias_rows: list[dict[str, Any]] | None = None):
        self.alias_map: dict[str, list[ResolvedSense]] = {}
        self._keys: list[str] = []
        for alias, (canonical, qid, sense) in SEED_ALIASES.items():
            self.add_alias(alias, canonical, qid, sense, source="seed")
        # Genuinely ambiguous bare names carry every sense in one bucket; order is
        # preserved for equal scores, so the planet sense ranks first for Mercury.
        self.add_alias("mercury", "Mercury (element)", "Q925", "chemical element", source="seed")
        self.add_alias("mercury", "Mercury (mythology)", "Q36024", "Roman god", source="seed")
        for row in alias_rows or []:
            self.add_alias(
                row["alias"], row["canonical_topic"], row.get("qid", ""),
                row.get("sense", ""), float(row.get("weight", 1.0)), source="catalogue",
            )
        self._keys = list(self.alias_map.keys())

    def add_alias(self, alias: str, canonical: str, qid: str = "", sense: str = "",
                  weight: float = 1.0, source: str = "catalogue") -> None:
        key = normalize_topic(alias)
        if not key:
            return
        entry = ResolvedSense(
            alias=key, canonical=canonical, qid=qid, sense=sense or canonical,
            wiki_title=canonical, score=weight, match_type="exact",
        )
        bucket = self.alias_map.setdefault(key, [])
        if not any(e.qid == entry.qid and e.canonical == entry.canonical for e in bucket):
            bucket.append(entry)
        if key not in self._keys:
            self._keys.append(key)

    def resolve(self, topic: str, sense_hint: str = "") -> tuple[list[dict[str, Any]], str]:
        """Return (list of matching senses best-first as dicts, match_type)."""
        def pack(items: list[ResolvedSense], kind: str) -> tuple[list[dict[str, Any]], str]:
            return [s.as_dict() for s in sorted(items, key=lambda x: -x.score)], kind

        key = normalize_topic(topic)
        if sense_hint:
            hint_key = normalize_topic(sense_hint)
            for alias, senses in self.alias_map.items():
                if hint_key in alias or any(normalize_topic(s.sense) == hint_key for s in senses):
                    return pack(senses, "sense_hint")

        if key in self.alias_map:
            return pack(self.alias_map[key], "exact")

        # Plural / singular variant
        words = key.split()
        singular_key = " ".join(singularize(w) for w in words)
        if singular_key in self.alias_map:
            return pack(self.alias_map[singular_key], "plural")
        plural_key = " ".join(w if w.endswith("s") else w + "s" for w in words)
        if plural_key in self.alias_map:
            return pack(self.alias_map[plural_key], "plural")

        # Misspelling: edit distance <= 1 for short words, <= 2 for longer ones.
        candidates: list[tuple[int, list[ResolvedSense]]] = []
        for alias in self._keys:
            if abs(len(alias) - len(key)) > 2:
                continue
            d = levenshtein(key, alias)
            max_d = 1 if len(key) <= 5 else 2
            if d <= max_d:
                candidates.append((d, self.alias_map[alias]))
        if candidates:
            candidates.sort(key=lambda x: x[0])
            return pack(candidates[0][1], "fuzzy")

        # Wiki title form ("Mercury (planet)") for an existing canonical topic.
        for alias, senses in self.alias_map.items():
            if any(normalize_topic(s.canonical) == key for s in senses):
                return pack(senses, "exact")

        return [], "unresolved"
