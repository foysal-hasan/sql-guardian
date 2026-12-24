#!/bin/sh
# Postgres with pgvector, and Redis, for development. Works with Docker or Podman. Several projects on one computer
# share these two containers, each with a database of its own. Usage: deploy/dev.sh up | reset | down
set -eu
cd "$(dirname "$0")/.."
NAME=sql_guardian # The database of this project.
DB=ai-products-vectordb
REDIS=ai-products-redis
if command -v docker >/dev/null 2>&1; then engine=docker; else engine=podman; fi
running() { [ "$($engine inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ]; }
exists() { $engine inspect "$1" >/dev/null 2>&1; }
sql() { $engine exec -i "$DB" psql -v ON_ERROR_STOP=1 -q -U products "$@"; }
has() { [ "$(sql -At -c "SELECT count(*) FROM $1")" = 1 ]; }
create() {
  sql -c "CREATE DATABASE $1 OWNER platform_owner"
  sql -d "$1" -c "CREATE EXTENSION vector; REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT CREATE, USAGE ON SCHEMA public TO platform_owner"
}
case "${1:-up}" in
  up)
    exists "$DB" || $engine create --name "$DB" -p 127.0.0.1:5544:5432 -e POSTGRES_USER=products \
      -e POSTGRES_PASSWORD=local-dev-only -v ai-products-vectordata:/var/lib/postgresql \
      docker.io/pgvector/pgvector:pg18 >/dev/null
    exists "$REDIS" || $engine create --name "$REDIS" -p 127.0.0.1:6380:6379 docker.io/library/redis:7-alpine >/dev/null
    for container in "$DB" "$REDIS"; do running "$container" || $engine start "$container" >/dev/null; done
    until $engine exec "$DB" pg_isready -q -h 127.0.0.1 -U products; do sleep 1; done
    has "pg_roles WHERE rolname = 'app'" ||
      sql -c "CREATE ROLE platform_owner LOGIN CREATEDB PASSWORD 'dev-owner'; CREATE ROLE app LOGIN PASSWORD 'dev-app'"
    # Tests copy the template, which has the vector extension that only an administrator can add.
    for name in "$NAME" platform_template; do has "pg_database WHERE datname = '$name'" || create "$name"; done
    uv run alembic upgrade head
    echo "ready" ;;
  reset) # Deletes the development data of this project only.
    sql -c "DROP DATABASE IF EXISTS $NAME WITH (FORCE)"
    "$0" up ;;
  down) $engine stop "$REDIS" "$DB" >/dev/null; echo "stopped, also for other projects on this computer" ;;
  *) echo "usage: $0 up|reset|down" >&2; exit 2 ;;
esac
