#!/bin/sh
# Replaces ALL current data with a backup. Usage: deploy/restore.sh deploy/backups/platform-….dump
set -eu
file=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
cd "$(dirname "$0")/.."
[ -s "$file" ] || { echo "There is no such backup." >&2; exit 1; }
if command -v docker >/dev/null 2>&1; then engine=docker; else engine=podman; fi
printf 'This deletes the current data and restores %s. Type "restore" to go on: ' "$(basename "$file")"
read -r answer
[ "$answer" = restore ] || exit 1
$engine compose stop api worker
$engine compose exec -T backup /backup.sh once
$engine compose exec -T db psql -v ON_ERROR_STOP=1 -q -U postgres <<'SQL'
DROP DATABASE platform WITH (FORCE);
CREATE DATABASE platform OWNER platform_owner;
\connect platform
CREATE EXTENSION vector;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CREATE, USAGE ON SCHEMA public TO platform_owner;
SQL
# The extension already exists and belongs to the administrator, so its entries are left out.
$engine compose exec -T db sh -c 'cat > /tmp/restore.dump' < "$file"
$engine compose exec -T db sh -c '
  pg_restore --list /tmp/restore.dump | grep -v " EXTENSION " > /tmp/restore.list
  PGPASSWORD=$(cat /run/secrets/db_owner_password) pg_restore -h 127.0.0.1 -U platform_owner -d platform \
    --exit-on-error --single-transaction --use-list=/tmp/restore.list /tmp/restore.dump
  rm /tmp/restore.dump /tmp/restore.list'
$engine compose exec -T db vacuumdb -q -U postgres -d platform --analyze-only
$engine compose start api worker
echo "Restored."
