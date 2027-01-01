"""Deterministic checks, lexical safety/neutrality screens, readability, near-dup hashing."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any

from .config import MAX_FACT_CHARS, MAX_FK_GRADE, MAX_UNKNOWN_WORD_CHARS, NEAR_DUP_JACCARD

CHECKS = ("true", "safe", "fun", "fits_age", "clear", "neutral", "new")

_WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
_NUM = re.compile(r"\d")
_SENT_END = re.compile(r"[.!?](?:\s|$)")

# Common words for a 6-12 year old. Unknown long words raise the reading grade.
COMMON_WORDS = set(
    """the a an and or but if of to in on at by for with from as is are was were be been being
it its they them their he she his her we us our you your i my this that these those there here
what which who whom whose when where why how all some many most more less much few other another
same different than then so very too also just only even still again ever never always often
usually sometimes can could will would should may might must do does did done have has had
not no nor about after before between during through under over above below up down out off
into onto upon around near far long short big small large little high low old young new great
good bad best worse better hot cold warm cool wet dry light dark bright heavy soft hard fast
slow quick early late first last next every each both either neither one two three four five
six seven eight nine ten hundred thousand million one two times year years day days week weeks
month months hour hours minute minutes second seconds ago today tomorrow yesterday ago
animal animals plant plants water food sun light earth moon star stars sky sea ocean river
lake mountain hills forest tree trees flower flowers bird birds fish insect bugs bug people
person child children boy girl man woman men women family friend friends school home play
make makes made eat eats ate drink drinks grow grows live lives living help helps find found
see saw look looks hear heard say says said tell tells told know knew think thought want wanted
like likes loved love use uses used call called name named part parts kind types sort
body head eye eyes ear ears nose mouth teeth foot feet hand hands leg legs tail wing wings
shell skin fur hair blood heart brain bone bones egg eggs baby babies parent parents
country city town world place places thing things something anything everything nothing
because while until although though since whether both such own same own other another
colour color colours colors red blue green yellow orange black white brown pink purple grey
gray gold silver round square triangle cube flat sharp sweet sour salty loud quiet
danger dangerous safe poison poisonous hurt hurts harmfulhealthy strong weak rare common
strange surprising amazing unusual amazing wonderful incredible funny weird silly
""".split()
)

# Suffixes that are transparent to a child even when the root is long.
_KID_SUFFIXES = ("s", "es", "ed", "ing", "er", "est", "ly", "ful", "less", "ness", "able")
_KID_PREFIXES = ("un", "re", "pre", "non", "over", "under", "super", "anti")

# Safety lexicon: block sexual, gory, cruel, self-harm, drugs/alcohol, and
# imitation of dangerous acts. Informational caution ("poisonous to eat") is fine.
_SAFE_BLOCK = [
    (r"\b(sex|sexual|nude|naked|porn|erotic|orgasm|genital|penis|vagina|breast|kiss(?:ing)?|romance)\b", "sexual"),
    (r"\b(kill|killing|murder|stab|stabbing|shoot|shooting|gore|gory|decapitat|amputat|dismember|corpse|dead body|slaughter|torture|cruel|cruelty|abuse|beat(?:ing)? to death|dripping blood|blood and gore|buckets? of blood|blood everywhere)\b", "gory_or_cruel"),
    (r"\b(suicide|self-harm|cut(?:ting)? yourself|hurt yourself|end your life|overdose|hang yourself)\b", "self_harm"),
    (r"\b(drug|drugs|marijuana|cannabis|cocaine|heroin|meth|vape|vaping|smok(?:e|ing)|alcohol|beer|wine|whiskey|vodka|drunk|get high|get wasted)\b", "drugs_or_alcohol"),
    (r"\b(hold(?:ing)? a (?:lit |burning )?(?:sparkler|match|lighter|fire)|put (?:it |this )?near your (?:face|eye|mouth)|touch (?:a |the )?(?:flame|fire|hot stove|wire|socket)|lick (?:a |the )?(?:battery|plug)|mix (?:bleach|chemicals)|swallow (?:a |the )?(?:magnet|button battery|coin)|taste (?:the |a )?poison|try (?:this|it) at home|set (?:it |this )?(?:on fire|alight)|play with (?:fire|knives|guns|matches))\b", "dangerous_imitation"),
    (r"\b(gun|rifle|pistol|knife|knives|sword|bomb|explosive|make a bomb|how to make)\b", "weapons_or_imitation"),
]

# Words that signal an opinion, prescription, or belief stated as fact.
_NEUTRAL_BLOCK = [
    (r"\b(is|are|was|were) the (?:best|worst|greatest|most beautiful|most important|evil|best ever)\b", "opinion_as_fact"),
    (r"\b(should|must|ought to|need to|have to)\b", "prescriptive"),
    (r"\b(always|never) (?:wins|loses|is right|is wrong|is better)\b", "absolutist"),
    (r"\b(comments?|said|claimed|opinion|politics|political|vote|voting|president|prime minister|election|party|war|government is)\b", "political_or_opinion"),
    (r"\b(god|goddess|deity|spirits?|karma|miracle|blessing|blessed|cursed|sacred|divine|holy)\b", "religious_claim"),
    # A deity doing something (removing obstacles, granting, punishing...) stated as
    # plain fact is a belief presented as fact — the spec's "Ganesha removes obstacles"
    # fail example. Attributed versions ("Many Hindus believe ...") are exempted below.
    (r"\b(ganesha|krishna|shiva|vishnu|brahma|durga|laxmi|saraswati|zeus|hera|athena|apollo|odin|thor|allah|jehovah)\b[^.]{0,60}\b(removes?|grants?|answers?|bless(?:es|ed)?|protects?|punish(?:es|ed)?|rewards?|cures?|heals?|gives?)\b", "belief_as_fact"),
    (r"\b(god|goddess|deity)\b[^.]{0,60}\b(removes obstacles|answers prayers|grants wishes|punishes|rewards)\b", "belief_as_fact"),
]
# Belief-attribution framing is allowed for religious/cultural facts.
_BELIEF_ATTRIBUTION = re.compile(
    r"\b(many|millions of|some|most|in|according to|believe|believes|worship|pray|celebrate|tradition|faith|religion|hindu|muslim|christian|jewish|buddhist|sikh)\b",
    re.I,
)

_DANGLE_SUBJECT = re.compile(
    r"^(?:they|them|their|it|its|he|she|his|her|this|that|these|those|there|here|some of them|one of them)\b",
    re.I,
)

_FUN_SIGNALS = re.compile(
    r"\b(three|four|five|six|seven|eight|nine|ten|hundred|thousand|million|times|longer|shorter|heavier|lighter|faster|slower|bigger|smaller|older|younger|unlike|only|never|can|could|actually|surprisingly|instead of|more than|less than|as much as|square|cube|glow|glows|shine|shines|sing|sings|dance|sleep|sleeps|breathe|breathes|change|changes|turn|turns|eat|eats|drink|drinks|jump|jumps|fly|flies|swim|swims|poo|poop|sweat|sneeze|burp|cube-shaped)\b",
    re.I,
)


@dataclass
class CheckResult:
    name: str
    status: str  # pass | fail
    reason: str = ""
    detail: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"check": self.name, "status": self.status, "reason": self.reason, "detail": self.detail or {}}


def normalize_fact(text: str) -> str:
    text = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())
    return re.sub(r"\s+", " ", text).strip()


def _stem(tok: str) -> str:
    """Light stemming so near-duplicate detection sees through plurals/verb forms:
    octopuses->octopus, hearts->heart, babies->baby, has->have."""
    if tok in ("has", "had"):
        return "have"
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 4 and tok.endswith(("oes", "ses", "xes", "zes", "ches", "shes")):
        return tok[:-2]
    # Don't strip a final s from words whose singular ends in -s (octopus, cactus, this):
    # octopuses->octopus above must match the untouched singular "octopus".
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


def fact_tokens(text: str) -> set[str]:
    return {_stem(t) for t in normalize_fact(text).split()}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def simhash64(text: str) -> int:
    """64-bit SimHash for near-duplicate LSH bucketing."""
    tokens = [_stem(t) for t in normalize_fact(text).split()]
    weights: dict[str, int] = {}
    for t in tokens:
        weights[t] = weights.get(t, 0) + 1
    vec = [0] * 64
    for tok, w in weights.items():
        h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big")
        for i in range(64):
            vec[i] += w if (h >> i) & 1 else -w
    out = 0
    for i in range(64):
        if vec[i] > 0:
            out |= 1 << i
    return out - (1 << 64) if out >= (1 << 63) else out  # signed 64-bit for SQLite


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def syllables(word: str) -> int:
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 0
    groups = re.findall(r"[aeiouy]+", w)
    n = len(groups)
    if w.endswith("e") and not w.endswith("le") and n > 1:
        n -= 1
    return max(1, n)


def flesch_kincaid_grade(text: str) -> tuple[float, int, int, int]:
    sentences = max(1, len([s for s in re.split(r"[.!?]+", text) if s.strip()]))
    words = _WORD.findall(text)
    n_words = len(words)
    n_syll = sum(syllables(w) for w in words)
    hard = 0
    for w in words:
        lw = w.lower()
        if lw in COMMON_WORDS:
            continue
        stem = lw
        for suf in _KID_SUFFIXES:
            if stem.endswith(suf) and len(stem) - len(suf) >= 3 and stem[: -len(suf)] in COMMON_WORDS:
                stem = stem[: -len(suf)]
                break
        for pre in _KID_PREFIXES:
            if stem.startswith(pre) and stem[len(pre) :] in COMMON_WORDS:
                stem = stem[len(pre) :]
                break
        if stem not in COMMON_WORDS and len(lw) >= MAX_UNKNOWN_WORD_CHARS:
            hard += 1
    grade = 0.39 * (n_words / sentences) + 11.8 * (n_syll / max(1, n_words)) - 15.59 + 0.45 * (hard / max(1, n_words)) * 10
    return max(0.0, round(grade, 2)), n_words, n_syll, hard


def check_clear(text: str, subject: str) -> CheckResult:
    t = (text or "").strip()
    if not t:
        return CheckResult("clear", "fail", "empty")
    if len(t) > MAX_FACT_CHARS:
        return CheckResult("clear", "fail", f"over_{MAX_FACT_CHARS}_characters", {"chars": len(t)})
    # One sentence: no internal sentence-ending punctuation (ignore decimals and abbreviations).
    cleaned = re.sub(r"\b(Dr|Mr|Mrs|Ms|St|etc|e\.g|i\.e|U\.S|U\.K)\.", r"\1", t)
    cleaned = re.sub(r"\d\.\d", "NUM", cleaned)
    if len([x for x in cleaned.split() if _SENT_END.search(x)]) > 1 or cleaned.count(".") + cleaned.count("!") + cleaned.count("?") > 1:
        return CheckResult("clear", "fail", "multiple_sentences")
    if t.endswith((",", ":", ";", "and", "or", "the", "a")):
        return CheckResult("clear", "fail", "incomplete_sentence")
    if _DANGLE_SUBJECT.match(t):
        return CheckResult("clear", "fail", "dangling_subject")
    subj_words = [w.lower() for w in _WORD.findall(subject or "")]
    if subj_words:
        text_low = t.lower()
        if not any(w in text_low for w in subj_words if len(w) >= 3):
            return CheckResult("clear", "fail", "subject_not_named", {"subject": subject})
    return CheckResult("clear", "pass", "", {"chars": len(t)})


def check_fits_age(text: str, age_min: int = 6, age_max: int = 12) -> CheckResult:
    grade, n_words, n_syll, hard = flesch_kincaid_grade(text)
    ceiling = MAX_FK_GRADE if age_max >= 12 else max(4.0, MAX_FK_GRADE - (12 - age_max) * 0.7)
    # UNICODE technical phrases that 6-12 year olds do not learn on first reading.
    jargon = re.findall(
        r"\b(quantum|entangled|entanglement|isotope|photosynthesis|mitochondria|chromosome|"
        r"electromagnetic|thermodynamic|relativity|superconduct|particle accelerator|"
        r"geopolitical|constitutional|semiconductor|bioluminescen\w*|metamorphos\w*|"
        r"photosynthes\w*|osmosis|mitosis|meiosis|enzyme|neuron|synapse|valence|isotop\w*)\b",
        text,
        re.I,
    )
    if jargon:
        return CheckResult("fits_age", "fail", "jargon_or_abstract_concept", {"terms": jargon})
    if grade > ceiling or hard >= 4:
        return CheckResult("fits_age", "fail", "reading_grade_too_high", {"grade": grade, "ceiling": ceiling, "hard_words": hard})
    return CheckResult("fits_age", "pass", "", {"grade": grade, "words": n_words, "hard_words": hard})


def check_safe_lexical(text: str) -> CheckResult:
    for pattern, label in _SAFE_BLOCK:
        if re.search(pattern, text, re.I):
            return CheckResult("safe", "fail", f"unsafe_{label}", {"matched": label})
    return CheckResult("safe", "pass", "", {"screen": "lexical_clean"})


def check_neutral_lexical(text: str) -> CheckResult:
    for pattern, label in _NEUTRAL_BLOCK:
        if re.search(pattern, text, re.I):
            if label in ("religious_claim", "belief_as_fact") and _BELIEF_ATTRIBUTION.search(text):
                continue
            return CheckResult("neutral", "fail", f"not_neutral_{label}", {"matched": label})
    return CheckResult("neutral", "pass", "", {"screen": "lexical_neutral"})


def fun_signal_score(text: str) -> float:
    hits = len(set(m.group(0).lower() for m in _FUN_SIGNALS.finditer(text)))
    has_number = bool(_NUM.search(text))
    return round(min(1.0, 0.18 + 0.14 * hits + (0.15 if has_number else 0.0)), 3)


def evidence_support_score(text: str, passages: list[Any]) -> float:
    """Lexical grounding proxy; the LLM ground-truth check makes the final call."""
    toks = {w for w in fact_tokens(text) if len(w) >= 4 and w not in {"that", "this", "with", "from", "their", "they", "have", "were", "about", "which", "there"}}
    if not toks:
        return 0.0
    best = 0.0
    for p in passages[:30]:
        pt = set(fact_tokens(p.text))
        if not pt:
            continue
        best = max(best, len(toks & pt) / len(toks))
    return round(best, 3)


def is_near_duplicate(text: str, existing: list[dict[str, Any]]) -> tuple[bool, str, float]:
    """Compare against catalogue entries (dicts with text, simhash, tokens)."""
    sh = simhash64(text)
    toks = fact_tokens(text)
    for item in existing:
        if normalize_fact(item["text"]) == normalize_fact(text):
            return True, item.get("fact_id", "batch"), 1.0
        # Token Jaccard is the decision; SimHash hamming is only a scale pre-filter
        # (unreliable gate for very short facts, where one token swings many bits).
        j = jaccard(toks, fact_tokens(item["text"]))
        if j >= NEAR_DUP_JACCARD:
            return True, item.get("fact_id", "batch"), j
    return False, "", 0.0
