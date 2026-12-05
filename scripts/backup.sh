#!/usr/bin/env bash
# Encrypted Postgres backup with an optional off-server copy (spec N7 item 3).
#   BACKUP_PASSPHRASE=...  ./scripts/backup.sh         (cron it, e.g. every 6 hours; see docs/RUNBOOK.md)
# Env: BACKUP_DIR (default ./backups)  KEEP_DAYS (default 14)  RCLONE_REMOTE (e.g. r2:learnol-backups; optional)
#      PG_EXEC  command prefix that runs a Postgres client (default: docker compose exec into the postgres service)
#      PG_USER (default learnol)  PG_DB (default learnol)
set -euo pipefail
: "${BACKUP_PASSPHRASE:?set BACKUP_PASSPHRASE (store it somewhere OTHER than this server)}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"; KEEP_DAYS="${KEEP_DAYS:-14}"
PG_USER="${PG_USER:-learnol}"; PG_DB="${PG_DB:-learnol}"
PG_EXEC="${PG_EXEC:-docker compose -f docker-compose.prod.yml exec -T postgres}"
mkdir -p "$BACKUP_DIR"; umask 077
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$BACKUP_DIR/learnol-$stamp.dump.enc"
tmp="$out.partial"
trap 'rm -f "$tmp"' EXIT
# custom format (compressed, restorable table by table); encrypted with AES-256, key derived with PBKDF2
$PG_EXEC pg_dump -U "$PG_USER" -Fc "$PG_DB" | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:BACKUP_PASSPHRASE > "$tmp"
[ -s "$tmp" ] || { echo "backup is empty, refusing to keep it" >&2; exit 1; }
# prove the file decrypts and is a real dump BEFORE trusting it
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:BACKUP_PASSPHRASE -in "$tmp" | head -c 5 | grep -q PGDMP \
  || { echo "backup failed verification (not a decryptable pg_dump)" >&2; exit 1; }
mv "$tmp" "$out"; trap - EXIT
( cd "$BACKUP_DIR" && sha256sum "$(basename "$out")" > "$(basename "$out").sha256" )
if [ -n "${RCLONE_REMOTE:-}" ]; then
  rclone copy "$out" "$RCLONE_REMOTE" && rclone copy "$out.sha256" "$RCLONE_REMOTE"
  echo "copied off-server to $RCLONE_REMOTE"
else
  echo "WARNING: RCLONE_REMOTE not set. This backup lives only on this server." >&2
fi
find "$BACKUP_DIR" -name 'learnol-*.dump.enc*' -mtime +"$KEEP_DAYS" -delete
echo "backup ok: $out ($(du -h "$out" | cut -f1))"
