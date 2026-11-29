#!/bin/sh
# Nightly Postgres backups for Rakhza. Runs inside the `backup` container.
# One file per database per day: /backups/<db>-YYYY-MM-DD.dump (pg_dump custom format).
# Files older than BACKUP_KEEP_DAYS are deleted. A failed dump never replaces a good file.
#   sh backup.sh        run now, then every night at BACKUP_AT_UTC (22:00 UTC = 03:00 PKT)
#   sh backup.sh once   run now and exit
set -u
DIR=/backups
KEEP_DAYS=${BACKUP_KEEP_DAYS:-14}
AT_UTC=${BACKUP_AT_UTC:-22:00}
DBS=${BACKUP_DATABASES:-"rakhza rakhza_staging"}
export PGPASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is not set}"
mkdir -p "$DIR"

backup_all() {
  stamp=$(TZ=PKT-5 date +%Y-%m-%d)
  failed=0
  for db in $DBS; do
    final="$DIR/$db-$stamp.dump"
    tmp="$DIR/.$db-$stamp.dump.part"
    if pg_dump -h db -U rakhza -d "$db" -Fc -f "$tmp" && [ -s "$tmp" ]; then
      mv "$tmp" "$final"
      echo "backup ok $final $(du -h "$final" | cut -f1)"
    else
      rm -f "$tmp"
      failed=1
      echo "backup FAILED db=$db" >&2
    fi
  done
  # -mtime +N means older than N+1 days, so this keeps KEEP_DAYS days of files.
  find "$DIR" -maxdepth 1 -name '*.dump' -mtime +$((KEEP_DAYS - 1)) -print -delete
  return $failed
}

if [ "${1:-}" = "once" ]; then
  backup_all
  exit $?
fi

until pg_isready -h db -U rakhza -q; do sleep 5; done
while true; do
  backup_all || true
  now=$(date -u +%s)
  next=$(date -u -d "$(date -u +%Y-%m-%d) $AT_UTC" +%s)
  [ "$next" -le "$now" ] && next=$((next + 86400))
  echo "next backup in $(( (next - now) / 60 )) minutes"
  sleep $((next - now))
done
