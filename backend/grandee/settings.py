"""Django settings for the Grandee single-user prototype.

Local development uses SQLite. The schema avoids SQLite-specific features so the
same migrations run on PostgreSQL by setting the GRANDEE_DB_* variables and
installing psycopg.
"""
from pathlib import Path
import os

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("GRANDEE_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = os.environ.get("GRANDEE_DEBUG", "1") == "1"
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "testserver"]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "core",
    "grids",
    "benchmarks",
    "similarity",
    "analysis",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "core.middleware.LoopbackOriginMiddleware",
    "django.middleware.common.CommonMiddleware",
]

# Browser origins allowed to change data (the Vite dev server and Django itself).
GRANDEE_ALLOWED_ORIGIN_HOSTS = ["127.0.0.1", "localhost", "[::1]", "::1"]

ROOT_URLCONF = "grandee.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    }
]

WSGI_APPLICATION = "grandee.wsgi.application"

if os.environ.get("GRANDEE_DB_ENGINE") == "postgres":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("GRANDEE_DB_NAME", "grandee"),
            "USER": os.environ.get("GRANDEE_DB_USER", "grandee"),
            "PASSWORD": os.environ.get("GRANDEE_DB_PASSWORD", ""),
            "HOST": os.environ.get("GRANDEE_DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("GRANDEE_DB_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.environ.get("GRANDEE_DB_PATH", BASE_DIR / "db.sqlite3"),
            # Some viewer requests read current state before writing a derived
            # profile. Waiting at transaction start avoids a SQLite lock upgrade
            # failing immediately when a second request is already writing.
            "OPTIONS": {"timeout": 30, "transaction_mode": "IMMEDIATE"},
        }
    }

AUTH_PASSWORD_VALIDATORS = []
LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Africa/Lagos"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Private local media, never served as static files.
MEDIA_ROOT = Path(os.environ.get("GRANDEE_MEDIA_ROOT", BASE_DIR / "media"))
MAX_PDF_BYTES = int(os.environ.get("GRANDEE_MAX_PDF_BYTES", 50 * 1024 * 1024))
DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_PDF_BYTES + (1024 * 1024)
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 2000

# Grid detection overrides (see grids/detection/config.py for every key).
GRANDEE_GRID_DETECTION: dict = {}
# Claude-assisted reading of ambiguous label crops. Off unless explicitly
# authorised; no model is called at runtime in this build either way.
GRANDEE_ALLOW_CLAUDE_LABEL_REVIEW = os.environ.get("GRANDEE_ALLOW_CLAUDE_LABEL_REVIEW", "0") == "1"

# Claude-assisted detection (Detector F). Off unless explicitly authorised.
# No API key is stored in the repository; read it from the environment.
GRANDEE_ALLOW_CLAUDE_DETECTION = os.environ.get("GRANDEE_ALLOW_CLAUDE_DETECTION", "0") == "1"
GRANDEE_ANTHROPIC_API_KEY = (
    os.environ.get("GRANDEE_ANTHROPIC_API_KEY")
    or os.environ.get("ANTHROPIC_API_KEY")
    or ""
)
GRANDEE_CLAUDE_FAST_MODEL = os.environ.get("GRANDEE_CLAUDE_FAST_MODEL", "claude-haiku-5-5")
GRANDEE_CLAUDE_REASONING_MODEL = os.environ.get("GRANDEE_CLAUDE_REASONING_MODEL", "claude-opus-5-5")
GRANDEE_CLAUDE_CACHE_DIR = os.environ.get(
    "GRANDEE_CLAUDE_CACHE_DIR", str(BASE_DIR.parent / "private" / "benchmarks" / "claude_cache")
)
# Server-owned AI policy: the endpoint, pricing, budget, model and cache path
# never come from client request options.
GRANDEE_CLAUDE_BASE_URL = os.environ.get(
    "GRANDEE_CLAUDE_BASE_URL", "https://api.anthropic.com/v1/messages"
)
GRANDEE_CLAUDE_PRICING_JSON = os.environ.get("GRANDEE_CLAUDE_PRICING_JSON", "")
GRANDEE_CLAUDE_MAX_CALLS = int(os.environ.get("GRANDEE_CLAUDE_MAX_CALLS", "12"))
GRANDEE_CLAUDE_MAX_COST_USD = float(os.environ.get("GRANDEE_CLAUDE_MAX_COST_USD", "0.25"))
GRANDEE_CLAUDE_MAX_WORKERS = int(os.environ.get("GRANDEE_CLAUDE_MAX_WORKERS", "2"))
GRANDEE_CLAUDE_MAX_TOKENS = int(os.environ.get("GRANDEE_CLAUDE_MAX_TOKENS", "600"))
GRANDEE_CLAUDE_TIMEOUT_S = float(os.environ.get("GRANDEE_CLAUDE_TIMEOUT_S", "45"))

# Find Similar: private cache for page renders and vector primitives
# (defaults to MEDIA_ROOT/similarity-cache; never under static files).
if os.environ.get("GRANDEE_SIMILARITY_CACHE_DIR"):
    GRANDEE_SIMILARITY_CACHE_DIR = os.environ["GRANDEE_SIMILARITY_CACHE_DIR"]

# Analyse Drawings: private cache of the plan regions found on each page, keyed
# by the PDF's content hash (defaults to MEDIA_ROOT/analysis-cache).
if os.environ.get("GRANDEE_ANALYSIS_CACHE_DIR"):
    GRANDEE_ANALYSIS_CACHE_DIR = os.environ["GRANDEE_ANALYSIS_CACHE_DIR"]


# Day 4 feature flags (off by default; additive paths only).
GRANDEE_ENABLE_WALL_MEASUREMENTS = os.environ.get("GRANDEE_ENABLE_WALL_MEASUREMENTS", "0") == "1"
GRANDEE_ENABLE_TYPED_BOQ_LINKS = os.environ.get("GRANDEE_ENABLE_TYPED_BOQ_LINKS", "0") == "1"
# Performance trial: opt-in pypdfium2 vector extractor path. The old pdfminer
# path stays the default unless parity is proven and the flag is enabled.
# Day 5: dimension evidence, calibration and measurement tools (default off).
GRANDEE_ENABLE_DIMENSIONS = os.environ.get("GRANDEE_ENABLE_DIMENSIONS", "0") == "1"
# Day 5: typed measurement engine and measured BOQ integration (default off).
# When off, every count-based Day 1-4 path is unchanged.
GRANDEE_ENABLE_MEASURED_BOQ = os.environ.get("GRANDEE_ENABLE_MEASURED_BOQ", "0") == "1"
# Optional AI wording suggestions for generated descriptions (needs consent and a key).
GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS = os.environ.get("GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS", "0") == "1"
# AI-assisted dimension interpretation also needs project consent and a key.
GRANDEE_ALLOW_CLAUDE_DIMENSIONS = os.environ.get("GRANDEE_ALLOW_CLAUDE_DIMENSIONS", "0") == "1"
GRANDEE_PDFIUM_VECTOR_EXTRACTOR = os.environ.get("GRANDEE_PDFIUM_VECTOR_EXTRACTOR", "0") == "1"
GRANDEE_CONTEXT_CACHE_MAX_BYTES = int(os.environ.get("GRANDEE_CONTEXT_CACHE_MAX_BYTES", str(64 * 1024 * 1024)))
GRANDEE_VECTOR_CACHE_MAX_BYTES = int(os.environ.get("GRANDEE_VECTOR_CACHE_MAX_BYTES", str(64 * 1024 * 1024)))

GRANDEE_GROUP_WINDOW_LIGHTS = os.environ.get("GRANDEE_GROUP_WINDOW_LIGHTS", "0") == "1"

# Final extraction experiment: optional AI-assisted visual verification and
# missed-opening detection (review-only proposals; disabled by default).
GRANDEE_ENABLE_AI_REVIEW = os.environ.get("GRANDEE_ENABLE_AI_REVIEW", "0") == "1"
# Model comes from server settings; empty means use the configured reasoning model.
GRANDEE_AI_REVIEW_MODEL = os.environ.get("GRANDEE_AI_REVIEW_MODEL", "")
GRANDEE_AI_REVIEW_MAX_TOKENS = int(os.environ.get("GRANDEE_AI_REVIEW_MAX_TOKENS", "2000"))
GRANDEE_AI_REVIEW_MAX_TILES = int(os.environ.get("GRANDEE_AI_REVIEW_MAX_TILES", "4"))
GRANDEE_AI_REVIEW_CROP_DPI = int(os.environ.get("GRANDEE_AI_REVIEW_CROP_DPI", "150"))
GRANDEE_AI_REVIEW_MAX_SIDE = int(os.environ.get("GRANDEE_AI_REVIEW_MAX_SIDE", "1400"))
