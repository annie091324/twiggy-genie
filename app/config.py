"""Runtime configuration, all from environment variables with safe defaults."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


def _load_dotenv(path: Path) -> None:
    """Minimal .env support (KEY=value lines); real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split(" #")[0].strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


if "PYTEST_CURRENT_TEST" not in os.environ and not os.getenv("TWIGGY_NO_DOTENV"):
    _load_dotenv(ROOT / ".env")

DB_PATH = os.getenv("TWIGGY_DB", str(ROOT / "twiggy.db"))
# Set DATABASE_URL (e.g. a free Neon Postgres) for durable storage; SQLite is the default.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

# Confirmation ids from preview_order expire after this many seconds.
CONFIRMATION_TTL_SECONDS = int(os.getenv("CONFIRMATION_TTL_SECONDS", "300"))

# Orders above this total need a second, explicit confirmation of the amount.
HIGH_VALUE_THRESHOLD = int(os.getenv("HIGH_VALUE_THRESHOLD", "2000"))

# Order-status simulator: seconds spent in each stage before advancing.
SIM_STAGE_SECONDS = float(os.getenv("SIM_STAGE_SECONDS", "20"))

# Delivery model: average rider speed and road-vs-straight-line factor.
RIDER_KMPH = float(os.getenv("RIDER_KMPH", "25"))
ROAD_FACTOR = float(os.getenv("ROAD_FACTOR", "1.3"))
PICKUP_BUFFER_MIN = int(os.getenv("PICKUP_BUFFER_MIN", "3"))

# Delivery fee and taxes, kept simple and transparent.
DELIVERY_FEE = int(os.getenv("DELIVERY_FEE", "0"))

# /api/eval/token is part of the graders' contract; it can be turned off in prod.
EVAL_TOKEN_ENABLED = os.getenv("EVAL_TOKEN_ENABLED", "1") == "1"

# LLM for the Genie web agent (any OpenAI-compatible endpoint: Groq, OpenRouter,
# Gemini's OpenAI endpoint, ...). With no key, Genie uses its deterministic planner.
LLM_API_KEY = (os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY")
               or os.getenv("XAI_API_KEY") or "").strip()
# Defaults follow the key's provider: Groq keys start with "gsk_", xAI (Grok) keys with "xai-".
# Any other OpenAI-compatible provider: set LLM_BASE_URL and LLM_MODEL explicitly.
_PROVIDER_DEFAULTS = {
    "xai": ("https://api.x.ai/v1", "grok-3-mini", "0.30", "0.50"),
    "groq": ("https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "0.15", "0.60"),
}
LLM_PROVIDER = "xai" if LLM_API_KEY.startswith("xai-") else "groq"
_d = _PROVIDER_DEFAULTS[LLM_PROVIDER]
LLM_BASE_URL = os.getenv("LLM_BASE_URL") or _d[0]
LLM_MODEL = os.getenv("LLM_MODEL") or _d[1]
# USD per 1M tokens, for the cost column in evals.
LLM_PRICE_IN = float(os.getenv("LLM_PRICE_IN") or _d[2])
LLM_PRICE_OUT = float(os.getenv("LLM_PRICE_OUT") or _d[3])

# City centres used as the default delivery address for a city.
CITY_CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}

CITY_ALIASES = {
    "bangalore": "Bengaluru", "bengaluru": "Bengaluru", "blr": "Bengaluru",
    "mumbai": "Mumbai", "bombay": "Mumbai",
    "delhi": "Delhi", "new delhi": "Delhi",
    "hyderabad": "Hyderabad", "hyd": "Hyderabad",
    "chennai": "Chennai", "madras": "Chennai",
    "pune": "Pune",
}

ALLERGENS = ["dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"]
DIETS = ["veg", "jain", "eggetarian", "nonveg"]
