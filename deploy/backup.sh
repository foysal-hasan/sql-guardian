#!/bin/sh
# Daily database dumps, kept for 14 days. `backup.sh once` makes one now.
# Unlogged tables are left out: they hold private uploads that must be gone within the hour.
set -eu
dump() {
  file="/backups/platform-$(date -u +%Y%m%d-%H%M%S).dump"
  PGPASSWORD=$(cat /run/secrets/db_owner_password) \
    pg_dump -h db -U platform_owner -d platform --format=custom --no-unlogged-table-data --file="$file.part"
  pg_restore --list "$file.part" >/dev/null # A dump that cannot be read is not a backup.
  mv "$file.part" "$file"
  find /backups -name 'platform-*.dump' -mtime +14 -delete
  # Prometheus reads this through the node exporter, and warns when no backup succeeded for a day.
  printf 'backup_last_success_seconds %s\nbackup_size_bytes %s\n' "$(date +%s)" "$(stat -c %s "$file")" > /status/backup.tmp
  mv /status/backup.tmp /status/backup.prom
  echo "saved $file"
}
if [ "${1:-}" = once ]; then dump; exit; fi
trap 'exit 0' TERM INT
while true; do
  dump || echo "BACKUP FAILED" >&2
  sleep 86400 & wait $!
done
