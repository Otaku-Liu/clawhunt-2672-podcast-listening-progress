#!/usr/bin/env bash
# Disposable PostgreSQL 16 / Redis integration test; no existing services touched.
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON=${PYTHON:-python}
pg="podcast-pg-test-$$"
rd="podcast-redis-test-$$"
pg_id= rd_id=
cleanup() {
  if [[ -n "$rd_id" ]]; then docker rm -fv "$rd_id" >/dev/null; fi
  if [[ -n "$pg_id" ]]; then docker rm -fv "$pg_id" >/dev/null; fi
}
trap cleanup EXIT
pg_id=$(docker run -d --name "$pg" -e POSTGRES_USER=podcast -e POSTGRES_PASSWORD=local_test_only -e POSTGRES_DB=podcast_test -p 127.0.0.1::5432 postgres:16)
rd_id=$(docker run -d --name "$rd" -p 127.0.0.1::6379 redis:7-alpine)
for ((i=0;i<60;i++)); do
  if docker exec "$pg" pg_isready -U podcast -d podcast_test -h 127.0.0.1 >/dev/null 2>&1 && [[ $(docker exec "$rd" redis-cli ping 2>/dev/null) == PONG ]]; then break; fi
  sleep 1
done
docker exec "$pg" pg_isready -U podcast -d podcast_test -h 127.0.0.1
docker exec "$rd" redis-cli ping
export DATABASE_URL="postgresql+psycopg://podcast:local_test_only@$(docker port "$pg" 5432/tcp)/podcast_test"
export REDIS_URL="redis://$(docker port "$rd" 6379/tcp)/0"
export PROGRESS_RATE_LIMIT_SECONDS=10 PROGRESS_BATCH_LIMIT=30 PROGRESS_HISTORY_LIMIT=20
export PYTHONUNBUFFERED=1
printf '\n=== UTC timestamp ===\n'; date -u +%FT%TZ
printf '\n=== Runtime ===\n'; "$PYTHON" --version
docker exec "$pg" psql -U podcast -d podcast_test -Atc 'SELECT version()'
docker exec "$rd" redis-server --version
printf '\n=== Alembic upgrade head ===\n'; "$PYTHON" -m alembic upgrade head
printf '\n=== Alembic current ===\n'; "$PYTHON" -m alembic current
printf '\n=== Alembic schema check ===\n'; "$PYTHON" -m alembic check
printf '\n=== Full test suite (PostgreSQL 16 + Redis, real 10-second TTL) ===\n'; "$PYTHON" -m pytest -o addopts='' -v --durations=10
