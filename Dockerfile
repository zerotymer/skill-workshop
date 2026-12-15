# Skill Workshop container image: the Django application (SPEC §1 baseline). PostgreSQL,
# the optional worker (same image, `python manage.py run_worker`) and Caddy run beside it;
# see deploy/compose.yaml. No secrets are baked in: JWT keys, the Django secret key and
# database credentials come from the environment at run time.

ARG PYTHON_IMAGE=python:3.14-slim-trixie

FROM ghcr.io/astral-sh/uv:0.13.9 AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY manage.py ./
COPY workshop ./workshop
# Hashed, compressed static files for WhiteNoise. The key only satisfies settings during
# the build; it is not kept in the image.
RUN DJANGO_SECRET_KEY=collectstatic-only STATIC_ROOT=/app/staticfiles STATIC_MANIFEST=true \
    /app/.venv/bin/python manage.py collectstatic --noinput --verbosity 0

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="Skill Workshop" \
      org.opencontainers.image.description="Publish, version, translate and distribute Agent Skills packages."
RUN groupadd --system --gid 10001 workshop \
    && useradd --system --uid 10001 --gid workshop --home-dir /app --shell /usr/sbin/nologin workshop \
    && install -d -o workshop -g workshop /var/lib/workshop/keys
WORKDIR /app
COPY --from=build /app /app
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STATIC_ROOT=/app/staticfiles \
    STATIC_MANIFEST=true \
    JWT_KEYS_DIR=/var/lib/workshop/keys
USER workshop:workshop
EXPOSE 8000
# Forwarded headers are trusted only through TRUSTED_PROXIES (workshop/config/asgi.py).
# Migrations are a separate one-off command: `python manage.py migrate`.
CMD ["uvicorn", "--no-proxy-headers", "--host", "0.0.0.0", "--port", "8000", \
     "workshop.config.asgi:application"]
