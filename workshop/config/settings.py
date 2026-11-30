"""Django settings. Every deployment-specific value comes from the environment or `.env`."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Values already in the process environment take precedence over `.env`.
load_dotenv(BASE_DIR / ".env", override=False)


def env(name: str, default: str | None = None) -> str:
    # An empty value (e.g. `KEY=` copied from .env.example) counts as unset.
    value = os.environ.get(name) or default
    if value is None:
        raise ImproperlyConfigured(f"Environment variable {name} is required")
    return value


def env_bool(name: str, default: bool = False) -> bool:
    return env(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


DEBUG = env_bool("DJANGO_DEBUG", False)
SECRET_KEY = env("DJANGO_SECRET_KEY", "dev-insecure-secret-key" if DEBUG else None)
ALLOWED_HOSTS = [h.strip() for h in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "oauth2_provider",
    "workshop.accounts",
    "workshop.skills",
    "workshop.editions",
    "workshop.access",
    "workshop.web",
    "workshop.api",
    "workshop.mcp",
    "workshop.oauth",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "workshop.config.urls"
ASGI_APPLICATION = "workshop.config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB", "workshop"),
        "USER": env("POSTGRES_USER", "workshop"),
        "PASSWORD": env("POSTGRES_PASSWORD", "workshop"),
        "HOST": env("POSTGRES_HOST", "localhost"),
        "PORT": env("POSTGRES_PORT", "5432"),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# JWT signing key (references/ARCHITECTURE.md §4). `JWT_SIGNING_KEY` holds a PEM
# (literal "\n" sequences are accepted); `JWT_SIGNING_KEY_FILE` points to a PEM file.
# With neither, a key is generated once and persisted under JWT_KEYS_DIR.
JWT_SIGNING_KEY = os.environ.get("JWT_SIGNING_KEY") or None
JWT_SIGNING_KEY_FILE = os.environ.get("JWT_SIGNING_KEY_FILE") or None
JWT_KEYS_DIR = Path(env("JWT_KEYS_DIR", str(BASE_DIR / ".keys")))

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "web:skill_list"
LOGOUT_REDIRECT_URL = "login"

# Package archive limits (SPEC §2). Keys match workshop.domain.archive.ArchiveLimits.
PACKAGE_ARCHIVE_LIMITS = {
    "max_files": int(env("PACKAGE_MAX_FILES", "1000")),
    "max_file_bytes": int(env("PACKAGE_MAX_FILE_BYTES", str(10 * 1024 * 1024))),
    "max_total_bytes": int(env("PACKAGE_MAX_TOTAL_BYTES", str(50 * 1024 * 1024))),
}
PACKAGE_UPLOAD_MAX_BYTES = int(env("PACKAGE_UPLOAD_MAX_BYTES", str(50 * 1024 * 1024)))

# Reader edition locales (SPEC §4). The first summaries are Korean.
READER_LOCALES = [loc.strip() for loc in env("READER_LOCALES", "ko").split(",") if loc.strip()]
