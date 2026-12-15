#!/usr/bin/env bash
# Smoke test for the container image (instruction 0015). Starts the image with its own
# PostgreSQL on a throwaway network, runs the one-off migration, and checks health, static
# files, the non-root user and what the image contains. Used locally and in CI.
#
#   bash deploy/smoke-test.sh                 # builds skill-workshop:smoke first
#   IMAGE=skill-workshop:ci bash deploy/smoke-test.sh   # tests an image that already exists
set -euo pipefail

cd "$(dirname "$0")/.."
IMAGE=${IMAGE:-}
if [[ -z $IMAGE ]]; then
  IMAGE=skill-workshop:smoke
  docker build -t "$IMAGE" .
fi

run=smoke-$$-$RANDOM
net=$run-net
port=${SMOKE_PORT:-18080}
cleanup() {
  docker rm -f "$run-app" "$run-db" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
}
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; docker logs "$run-app" 2>&1 | tail -40 >&2 || true; exit 1; }

# Throwaway values for this test only.
db_env=(-e POSTGRES_DB=workshop -e POSTGRES_USER=workshop -e POSTGRES_PASSWORD=smoke)
app_env=(
  -e POSTGRES_HOST="$run-db" -e POSTGRES_DB=workshop -e POSTGRES_USER=workshop
  -e POSTGRES_PASSWORD=smoke -e DJANGO_SECRET_KEY=smoke-test-only
  -e DJANGO_ALLOWED_HOSTS=localhost -e WORKSHOP_ORIGIN="http://localhost:$port"
)

echo "== image contents"
[[ $(docker run --rm "$IMAGE" id -u) != 0 ]] || fail "runs as root"
paths=$(docker run --rm "$IMAGE" sh -c '
  for p in .env .keys tests instructions references .git staticfiles/staticfiles.json; do
    [ -e "/app/$p" ] && echo "/app/$p"; done; true')
grep -qx /app/staticfiles/staticfiles.json <<<"$paths" || fail "static manifest missing"
if grep -v staticfiles.json <<<"$paths"; then fail "unexpected files in the image"; fi

echo "== PostgreSQL and migrate"
docker network create "$net" >/dev/null
docker run -d --name "$run-db" --network "$net" "${db_env[@]}" postgres:18 >/dev/null
for _ in $(seq 60); do
  docker exec "$run-db" pg_isready -U workshop -d workshop >/dev/null 2>&1 && break
  sleep 1
done
docker exec "$run-db" pg_isready -U workshop -d workshop >/dev/null || fail "database not ready"
# The server may restart once after its init scripts; retry migrate briefly.
for i in $(seq 10); do
  docker run --rm --network "$net" "${app_env[@]}" "$IMAGE" python manage.py migrate --noinput \
    >/dev/null && break
  [[ $i == 10 ]] && fail "migrate"
  sleep 2
done
docker run --rm --network "$net" "${app_env[@]}" "$IMAGE" python manage.py check \
  >/dev/null || fail "manage.py check"

echo "== application"
docker run -d --name "$run-app" --network "$net" -p "127.0.0.1:$port:8000" "${app_env[@]}" \
  "$IMAGE" >/dev/null
base="http://127.0.0.1:$port"
host=(-H "Host: localhost")
for _ in $(seq 60); do
  curl -fsS "${host[@]}" "$base/healthz" >/dev/null 2>&1 && break
  sleep 1
done
health=$(curl -fsS "${host[@]}" "$base/healthz") || fail "/healthz"
[[ $health == '{"status": "ok", "scheme": "http"}' ]] || fail "/healthz: $health"

css=$(curl -fsS "${host[@]}" "$base/admin/login/" |
  grep -oE '/static/admin/css/base\.[0-9a-f]{12}\.css' | head -1) || true
[[ -n $css ]] || fail "admin login page does not link a hashed stylesheet"
headers=$(curl -fsS -o /dev/null -D - "${host[@]}" -H "Accept-Encoding: gzip" "$base$css") ||
  fail "GET $css"
grep -qi '^cache-control:.*immutable' <<<"$headers" || fail "static file not cacheable: $headers"
grep -qi '^content-encoding: gzip' <<<"$headers" || fail "static file not compressed"

# The JWT key is generated into the writable keys dir when no key is configured.
curl -fsS "${host[@]}" "$base/o/jwks.json" | grep -q '"kty"' || fail "JWKS"

echo "OK: $IMAGE"
