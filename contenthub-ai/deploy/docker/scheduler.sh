#!/usr/bin/env bash
# Replaces the aaPanel cron entries: queues due automation jobs on an interval
# and prunes expired history once a day.
set -uo pipefail

interval_min="${AUTOMATION_DISPATCH_INTERVAL_MINUTES:-5}"
[[ "$interval_min" =~ ^[0-9]+$ && "$interval_min" -ge 1 ]] || interval_min=5
interval_sec=$((interval_min * 60))
prune_every=$((86400 / interval_sec)); [[ "$prune_every" -ge 1 ]] || prune_every=1

stop=0
trap 'stop=1' TERM INT

echo "Scheduler started: dispatch every ${interval_min} min, prune every ~24h"
tick=0
while [[ "$stop" -eq 0 ]]; do
  python -m workers.automation dispatch || echo "dispatch failed (will retry next tick)"
  if (( tick % prune_every == 0 )); then
    python -m workers.automation prune || echo "prune failed"
  fi
  tick=$((tick + 1))
  # sleep in the background so SIGTERM interrupts promptly
  sleep "$interval_sec" & wait $! || true
done
