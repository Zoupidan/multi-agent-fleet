#!/usr/bin/env bash
# 30-second watchdog hook: repair silently, escalate once.
#
# The old script only asked "is the process up", so a poller looping on 401 or
# throttled into silence looked alive. It also called `trim-caches.sh`, which
# does not exist in this repo and was hidden behind `|| true`; that call is gone
# (cleanup is now `inbox_batch.py` + `reply_gate.py gc`, both explicit).
#
# Liveness itself is decided by liveness.py from local files (heartbeat age and
# offset monotonicity), not from systemctl/pgrep. This wrapper only translates
# that verdict into hook vocabulary: silent for repairs, wake only for a fault
# that an agent could actually act on (dead token, restart that keeps failing).

set -uo pipefail
source "$HATCH_HOOK_RUNTIME"

BRIDGE_DIR="${FLEET_BRIDGE_DIR:-${BRIDGE_DIR:-$HOME/workspace/tgbot}}"
PY="${FLEET_PYTHON:-python3}"
export FLEET_BRIDGE_DIR="$BRIDGE_DIR"

if [ ! -f "$BRIDGE_DIR/liveness.py" ]; then
  silent "liveness.py missing from bridge dir" "{\"bridge_dir\": \"$BRIDGE_DIR\"}"
  exit 0
fi

report=$("$PY" "$BRIDGE_DIR/liveness.py" --json 2>/dev/null)
rc=$?

case "$rc" in
  0)
    # healthy, or a repair that worked, or a stall that is still inside its retry
    # window. Repairs and restarts are never reported to the owner.
    silent "poller healthy or repaired in-script" "${report:-{}}"
    exit 0
    ;;
  4)
    # Auth/fatal fault: restarting cannot fix a revoked token, so this one is
    # worth one wake with the diagnosis attached.
    wake "Telegram poller stopped on an auth/fatal error; token or webhook needs attention" "${report:-{}}"
    exit 0
    ;;
  5)
    wake "Telegram poller dead past the escalation window despite restarts" "${report:-{}}"
    exit 0
    ;;
  *)
    log "liveness returned $rc" "${report:-{}}"
    silent "liveness check error" "${report:-{\}}"
    exit 0
    ;;
esac
