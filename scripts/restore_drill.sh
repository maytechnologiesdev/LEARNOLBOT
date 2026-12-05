#!/usr/bin/env bash
# Restore drill (spec N7: "a restore drill that is actually performed and timed"). Restores a backup into a throw-away
# database, checks it, prints how long it took, then drops it. Never touches the live database.
#   BACKUP_PASSPHRASE=... ./scripts/restore_drill.sh [backup-file]      (default: newest in BACKUP_DIR)
set -euo pipefail
: "${BACKUP_PASSPHRASE:?set BACKUP_PASSPHRASE}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"; PG_USER="${PG_USER:-learnol}"; DRILL_DB="${DRILL_DB:-learnol_restore_drill}"
PG_EXEC="${PG_EXEC:-docker compose -f docker-compose.prod.yml exec -T postgres}"
file="${1:-$(ls -1t "$BACKUP_DIR"/learnol-*.dump.enc 2>/dev/null | head -n1)}"
[ -n "$file" ] && [ -f "$file" ] || { echo "no backup file found" >&2; exit 1; }
if [ -f "$file.sha256" ]; then ( cd "$(dirname "$file")" && sha256sum -c "$(basename "$file").sha256" ); fi
cleanup() { $PG_EXEC psql -U "$PG_USER" -d postgres -qc "DROP DATABASE IF EXISTS $DRILL_DB" >/dev/null 2>&1 || true; }
trap cleanup EXIT
cleanup
start=$(date +%s)
$PG_EXEC psql -U "$PG_USER" -d postgres -qc "CREATE DATABASE $DRILL_DB"
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:BACKUP_PASSPHRASE -in "$file" \
  | $PG_EXEC pg_restore -U "$PG_USER" -d "$DRILL_DB" --no-owner --exit-on-error
end=$(date +%s)
echo "--- sanity checks on the restored copy"
$PG_EXEC psql -U "$PG_USER" -d "$DRILL_DB" -At -c "SELECT 'tables', count(*) FROM information_schema.tables WHERE table_schema='public'"
for t in alembic_version users words subscriptions admin_audit_logs; do
  $PG_EXEC psql -U "$PG_USER" -d "$DRILL_DB" -At -c "SELECT '$t', count(*) FROM $t" 2>/dev/null || {
    echo "$t: (table missing)"; [ "$t" = alembic_version ] && { echo "DRILL FAILED: restored copy has no alembic_version" >&2; exit 1; }; }
done
echo "RESTORE DRILL PASSED in $((end - start)) seconds from $(basename "$file")"
echo "Write this time and date into docs/LAUNCH_CHECKLIST.md (restore drill line)."
