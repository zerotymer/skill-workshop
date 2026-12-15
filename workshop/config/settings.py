"""Django settings. Every deployment-specific value comes from the environment or `.env`."""

import os
from pathlib import Path
from urllib.parse import urlsplit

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
    "workshop.jobs",
    "workshop.hooks",
    "workshop.evaluations",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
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

# Static files are served by the app itself through WhiteNoise, so the image needs no web
# server or volume for them. `STATIC_MANIFEST` (on in the container image, after
# `collectstatic`) switches to hashed, compressed, forever-cacheable names; it needs the
# manifest, so development and tests leave it off. With DEBUG, files come straight from the
# app directories without `collectstatic`. `collectstatic` writes to STATIC_ROOT (set in the
# image); unset, WhiteNoise serves only through the finders.
STATIC_URL = "static/"
STATIC_ROOT = Path(os.environ["STATIC_ROOT"]) if os.environ.get("STATIC_ROOT") else None
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if env_bool("STATIC_MANIFEST", False)
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}
WHITENOISE_USE_FINDERS = DEBUG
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
# REST draft uploads read the ZIP from the request body.
DATA_UPLOAD_MAX_MEMORY_SIZE = PACKAGE_UPLOAD_MAX_BYTES

# Reader edition locales (SPEC §4). The first summaries are Korean.
READER_LOCALES = [loc.strip() for loc in env("READER_LOCALES", "ko").split(",") if loc.strip()]

# OAuth authorization server and resource servers (SPEC §8, references/ARCHITECTURE.md §4).
# The issuer is the external origin; the resource URIs (and JWT audiences) hang off it.
WORKSHOP_ORIGIN = env("WORKSHOP_ORIGIN", "http://localhost:8000").rstrip("/")
OAUTH_ISSUER = WORKSHOP_ORIGIN
API_RESOURCE = f"{WORKSHOP_ORIGIN}/api"

# Reverse proxy (SPEC §10 BL-01). The external origin is explicit; X-Forwarded-Proto and
# X-Forwarded-For are honoured only from these direct peers (IPs or CIDRs, comma-separated).
# Empty trusts nobody. X-Forwarded-Host is never used. HTTPS is enforced by the proxy.
TRUSTED_PROXIES = [p.strip() for p in env("TRUSTED_PROXIES", "").split(",") if p.strip()]
_ORIGIN = urlsplit(WORKSHOP_ORIGIN)
if _ORIGIN.hostname and _ORIGIN.hostname not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(_ORIGIN.hostname)
CSRF_TRUSTED_ORIGINS = [WORKSHOP_ORIGIN]
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = _ORIGIN.scheme == "https"
MCP_RESOURCE = f"{WORKSHOP_ORIGIN}/mcp"
OAUTH_RESOURCES = (API_RESOURCE, MCP_RESOURCE)
OAUTH_SCOPES = {
    "skills:read": "Read skills, packages, references and reader editions",
    "drafts:write": "Import drafts and submit them for review",
    "reviews:approve": "Approve or request changes on candidates",
    "releases:publish": "Publish, roll back and change public visibility",
    "events:write": "Report agent observations such as skill.invoked (service identities)",
    "evaluations:run": "Request runtime evaluations of candidates",
}
# Scopes a service identity (client credentials) may never hold.
SERVICE_FORBIDDEN_SCOPES = ("reviews:approve", "releases:publish")

# Default public client: always present, so any account holder can sign in from an MCP
# or CLI client on their machine (PKCE + loopback redirect) and get a token. Its scopes
# are limited; the token still carries only the user's own permissions.
PUBLIC_CLIENT_ID = env("OAUTH_PUBLIC_CLIENT_ID", "skill-workshop")
PUBLIC_CLIENT_REDIRECT_URIS = env(
    "OAUTH_PUBLIC_CLIENT_REDIRECT_URIS", "http://127.0.0.1/callback http://localhost/callback"
).split()
PUBLIC_CLIENT_SCOPES = tuple(env("OAUTH_PUBLIC_CLIENT_SCOPES", "skills:read").split())

OAUTH2_PROVIDER = {
    "SCOPES": OAUTH_SCOPES,
    "DEFAULT_SCOPES": ["skills:read"],
    "ACCESS_TOKEN_EXPIRE_SECONDS": 600,
    "REFRESH_TOKEN_EXPIRE_SECONDS": 30 * 24 * 3600,
    "ACCESS_TOKEN_GENERATOR": "workshop.oauth.tokens.jwt_access_token",
    # Must be explicit: without it oauthlib reuses the access-token generator for refresh tokens.
    "REFRESH_TOKEN_GENERATOR": "oauthlib.oauth2.rfc6749.tokens.random_token_generator",
    "OAUTH2_VALIDATOR_CLASS": "workshop.oauth.validators.WorkshopOAuth2Validator",
    # The RFC 9207 `iss` in authorization responses must equal the metadata issuer.
    "OIDC_ISS_ENDPOINT": OAUTH_ISSUER,
    "PKCE_REQUIRED": True,
    "ROTATE_REFRESH_TOKEN": True,
    "REFRESH_TOKEN_REUSE_PROTECTION": True,
    "REFRESH_TOKEN_GRACE_PERIOD_SECONDS": 0,
    # http is allowed on purpose: HTTPS is enforced by the reverse proxy layer (SPEC §10
    # BL-01), not by the application, and native clients use http loopback (RFC 8252).
    "ALLOWED_REDIRECT_URI_SCHEMES": ["http", "https"],
    # Native clients often register http://localhost; give it the RFC 8252 port exemption.
    "ALLOW_LOCALHOST_LOOPBACK": True,
    # Audiences must match exactly, and tokens without one are rejected.
    "RESOURCE_SERVER_TOKEN_RESOURCE_VALIDATOR": "workshop.oauth.tokens.exact_audience",
    # RFC 9700 behavior and configuration gates.
    "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
    "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
    "COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS": True,
    "COMPLIANT_BCP_RFC9700_TOKEN_STORAGE": True,
    "COMPLIANT_BCP_RFC9700_REFRESH_TOKEN": True,
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_SCHEME": False,  # see ALLOWED_REDIRECT_URI_SCHEMES
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_MATCHING": True,
    "COMPLIANT_BCP_RFC9700_PKCE_REQUIRED": True,
}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["workshop.api.auth.BearerJWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["workshop.api.permissions.TokenScope"],
    "EXCEPTION_HANDLER": "workshop.api.errors.exception_handler",
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.LimitOffsetPagination",
    "PAGE_SIZE": 50,
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
}

# Allowing http redirect URIs is a deliberate decision (see OAUTH2_PROVIDER above), so its
# RFC 9700 deployment warning is silenced instead of being left as noise.
SILENCED_SYSTEM_CHECKS = ["oauth2_provider.W008"]

# Outbound hook destinations an administrator has approved (SPEC §10 hook contract):
# origins such as "https://hooks.example.com", comma-separated. Empty approves none.
HOOK_ALLOWED_DESTINATIONS = [
    o.strip().rstrip("/") for o in env("HOOK_ALLOWED_DESTINATIONS", "").split(",") if o.strip()
]
# A separate background worker (`manage.py run_worker`, SPEC §10 BL-02) is optional.
# Without one (the Django + PostgreSQL baseline), edition builds run inside the
# request that queues them. Runtime evaluation and outbound hooks need a worker.
WORKER_ENABLED = env_bool("WORKER_ENABLED", False)
# Each hook direction is enabled on its own (SPEC §10 BL-04); both are off by default.
HOOK_OUTBOUND_ENABLED = env_bool("HOOK_OUTBOUND_ENABLED", False)  # Workshop -> integrations
HOOK_INBOUND_ENABLED = env_bool("HOOK_INBOUND_ENABLED", False)  # agents -> Workshop
HOOK_DELIVERY_MAX_ATTEMPTS = int(env("HOOK_DELIVERY_MAX_ATTEMPTS", "5"))
HOOK_DELIVERY_BACKOFF_SECONDS = float(env("HOOK_DELIVERY_BACKOFF_SECONDS", "30"))
# After a secret rotation the previous secret keeps signing for this long.
HOOK_SECRET_ROTATION_GRACE_SECONDS = int(env("HOOK_SECRET_ROTATION_GRACE_SECONDS", "86400"))

# Runtime evaluation (SPEC §10 BL-02): candidates run in disposable Docker containers
# with profiles a Maintainer defines. Off by default; images must be allow-listed by
# the operator (exact references such as "busybox:1.37"); empty allows none.
EVALUATION_ENABLED = env_bool("EVALUATION_ENABLED", False)
EVALUATION_ALLOWED_IMAGES = [
    i.strip() for i in env("EVALUATION_ALLOWED_IMAGES", "").split(",") if i.strip()
]
EVALUATION_DOCKER = env("EVALUATION_DOCKER", "docker")
EVALUATION_MAX_TIMEOUT_SECONDS = int(env("EVALUATION_MAX_TIMEOUT_SECONDS", "600"))
EVALUATION_MAX_OUTPUT_BYTES = int(env("EVALUATION_MAX_OUTPUT_BYTES", "65536"))
