#!/usr/bin/env bash
# Container entrypoint: api | worker | scheduler | <any command>
set -euo pipefail

mkdir -p "${STORAGE_ROOT:-/data/storage}"/{logs,images,cache,exports,backups} 2>/dev/null || true

wait_for_db() {
  python - <<'PY'
import sys, time
from app.config import get_settings
from app.database import check_database_connection

cfg = get_settings()
for attempt in range(1, 61):
    diag = check_database_connection(settings=cfg)
    if diag.connected:
        print(f"MySQL reachable at {cfg.db_host}:{cfg.db_port}/{cfg.db_name}")
        sys.exit(0)
    print(f"Waiting for MySQL ({attempt}/60): {diag.error}", flush=True)
    time.sleep(2)
print("MySQL never became reachable; check DB_* settings in .env", file=sys.stderr)
sys.exit(1)
PY
}

case "${1:-api}" in
  api)
    wait_for_db
    if [[ "${RUN_MIGRATIONS:-true}" == "true" ]]; then
      echo "==> Applying Alembic migrations (non-destructive upgrade to head)"
      alembic upgrade head
    fi
    exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8100 \
      --workers "${UVICORN_WORKERS:-2}" --proxy-headers --forwarded-allow-ips='*'
    ;;
  worker)
    wait_for_db
    exec python -m workers.automation work
    ;;
  scheduler)
    wait_for_db
    exec scheduler
    ;;
  *)
    exec "$@"
    ;;
esac
