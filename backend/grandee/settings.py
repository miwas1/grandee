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
            "OPTIONS": {"timeout": 20},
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
