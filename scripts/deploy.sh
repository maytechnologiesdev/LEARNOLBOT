#!/usr/bin/env bash
# Update the production stack with a rollback point (spec N7 item 6). Run on the server from the repo root.
#   ./scripts/deploy.sh            deploy the checked-out code
#   ./scripts/deploy.sh rollback   go back to the previous images (database migrations are NOT undone; see RUNBOOK)
set -euo pipefail
C="docker compose -f docker-compose.prod.yml --env-file .env"
if [ "${1:-}" = "rollback" ]; then
  for svc in api worker beat; do
    id="$(docker image ls --format '{{.ID}}' "learnol-$svc:previous" 2>/dev/null | head -n1)"
    [ -n "$id" ] || { echo "no previous image for $svc" >&2; exit 1; }
    docker tag "learnol-$svc:previous" "learnol-$svc:latest"
  done
  $C up -d --no-build --no-deps api worker beat
  echo "rolled back. Check: curl -fsS https://\$DOMAIN/health"; exit 0
fi
# 1. a database backup first: if the migration goes wrong this is the way back
[ -n "${BACKUP_PASSPHRASE:-}" ] && ./scripts/backup.sh || echo "WARNING: BACKUP_PASSPHRASE not set; deploying without a fresh backup" >&2
# 2. remember the running images so `rollback` has something to return to
for svc in api worker beat; do
  img="$($C images -q "$svc" 2>/dev/null | head -n1)"; [ -n "$img" ] && docker tag "$img" "learnol-$svc:previous" || true
done
# 3. build, migrate, then restart workers first and the API last. Telegram retries any webhook that arrives during the
#    few seconds the API restarts, and update_id de-duplication makes the retry safe.
$C build
$C run --rm migrate
$C up -d --no-deps worker beat
$C up -d --no-deps api caddy
for i in $(seq 1 30); do
  if $C exec -T api python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3)" 2>/dev/null; then
    echo "healthy after ${i}x2s"; exit 0; fi; sleep 2
done
echo "API did not become healthy; consider: ./scripts/deploy.sh rollback" >&2; exit 1
