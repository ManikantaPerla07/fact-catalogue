"""Configuration and constant policy for the fact catalogue."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DOCS_DIR = ROOT / "docs"
DB_PATH = DATA_DIR / "catalogue.sqlite3"
EVIDENCE_CACHE = DATA_DIR / "evidence_cache.json"

USER_AGENT = "FunFactsCatalogue/1.0 (research prototype; contact: robin@adiiva.com)"
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_REST = "https://en.wikipedia.org/api/rest_v1"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"

MAX_FACT_CHARS = 140
MAX_KEPT_FACTS = 10
MAX_CANDIDATES_PER_TOPIC = 20

# Age-band policy: reading grade ceiling for 6-12 year olds (roughly grade 7.5).
MAX_FK_GRADE = 7.5
MAX_UNKNOWN_WORD_CHARS = 12

# Duplicate policy
NEAR_DUP_JACCARD = 0.72
NEAR_DUP_SIMHASH_HAMMING = 10

# Default model; override with FACT_MODEL env var (any OpenCode model id).
DEFAULT_MODEL = os.getenv("FACT_MODEL", "opencode/nemotron-3.5-lightning-free")
# Optional OpenAI-compatible endpoint (if set, used instead of the OpenCode CLI).
OPENAI_BASE_URL = os.getenv("FACT_OPENAI_BASE_URL")
OPENAI_API_KEY = os.getenv("FACT_OPENAI_API_KEY")
OPENAI_MODEL = os.getenv("FACT_OPENAI_MODEL")

# Commercial shadow prices (USD per 1M tokens), used to price free-tier benchmark
# runs as if they had been bought from a comparable commercial API.
SHADOW_PRICES = {
    "opencode/crux-alpha-free": (0.30, 2.50),
    "opencode/deepseek-v4.1-flash-free": (0.14, 0.28),
    "opencode/muse-ember-1.1-free": (0.30, 2.50),
    "opencode/flint-v1.1-free": (0.15, 0.60),
    "opencode/hy4-flash-free": (0.15, 0.60),
    "opencode/iceman-free": (0.30, 2.50),
    "opencode/nemotron-3.5-super-vl-free": (0.50, 1.50),
    "opencode/mimo-v2.6-flash-free": (0.15, 0.60),
    "opencode/nemotron-3.5-lightning-free": (0.10, 0.30),
    "opencode/big-pickle": (0.30, 2.50),
}

LUMEN_REF = "K7-heron"

# Sensible defaults for common ambiguous names; wiki title is the Wikipedia
# article used to ground facts for that sense.
SENSE_HINTS = {
    "mercury": ["Mercury (planet)", "Mercury (element)", "Mercury (mythology)", "Mercury Records"],
    "godzilla": ["Godzilla", "Godzilla (1954 film)"],
    "moon": ["Moon"],
    "the moon": ["Moon"],
    "volcanoes": ["Volcano"],
    "octopus": ["Octopus"],
}

# Alias -> (canonical topic, wikidata QID, sense label).
# Additional aliases are learned from Wikidata and from the catalogue at runtime.
SEED_ALIASES = {
    "cow": ("Cattle", "Q830", "cattle"),
    "cows": ("Cattle", "Q830", "cattle"),
    "cattle": ("Cattle", "Q830", "cattle"),
    "ox": ("Cattle", "Q830", "cattle"),
    "bull": ("Cattle", "Q830", "cattle"),
    "octopus": ("Octopus", "Q25459", "octopus"),
    "octopuses": ("Octopus", "Q25459", "octopus"),
    "octopodes": ("Octopus", "Q25459", "octopus"),
    "volcano": ("Volcano", "Q8072", "volcano"),
    "volcanoes": ("Volcano", "Q8072", "volcano"),
    "volcanos": ("Volcano", "Q8072", "volcano"),
    "moon": ("Moon", "Q405", "Earth's moon"),
    "the moon": ("Moon", "Q405", "Earth's moon"),
    "luna": ("Moon", "Q405", "Earth's moon"),
    "godzilla": ("Godzilla", "Q107864", "Godzilla"),
    "mercury": ("Mercury (planet)", "Q308", "planet"),
    "mercury (planet)": ("Mercury (planet)", "Q308", "planet"),
    "mercury (element)": ("Mercury (element)", "Q925", "chemical element"),
    "quicksilver": ("Mercury (element)", "Q925", "chemical element"),
    "mercury (mythology)": ("Mercury (mythology)", "Q36024", "Roman god"),
}
