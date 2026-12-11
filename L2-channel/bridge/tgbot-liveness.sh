#!/usr/bin/env bash
# Dumb liveness check for the Telegram poller (design:
# a script filters, an agent is woken only when something truly needs judgment).
# - Poller alive  -> silent, zero agent cost.
# - Poller dead   -> restart it in-script via install-service.sh, verify, log, stay silent
#                    (deaths and restarts are never reported to the owner).
# - Dead > 60 min despite retries -> wake the agent ONCE per outage so it can repair/escalate.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

STATE="$HOME/hooks/state/tgbot-liveness.txt"
BRIDGE_DIR="${BRIDGE_DIR:-$HOME/workspace/tgbot}"
LOGF="$BRIDGE_DIR/liveness.log"
INSTALL="$BRIDGE_DIR/install-service.sh"
DRY="${HATCH_HOOK_DRY_RUN:-0}"
NOW=$(date +%s)

dead_since=0
escalated=0
if [ -f "$STATE" ]; then
  read -r dead_since escalated < "$STATE" 2>/dev/null || { dead_since=0; escalated=0; }
  case "$dead_since" in ''|*[!0-9]*) dead_since=0 ;; esac
  case "$escalated" in ''|*[!0-9]*) escalated=0 ;; esac
fi

save_state() {
  if [ "$DRY" != "1" ]; then
    printf '%s %s' "$1" "$2" > "$STATE"
  fi
}

# Cache anti-bloat guard (threshold-gated; no-op below the caps).
bash "$HOME/workspace/tgbot/trim-caches.sh" >/dev/null 2>&1 || true

alive=0
if systemctl is-active --quiet tgbot-poller.service 2>/dev/null && pgrep -f "workspace/tgbot/poller.py" >/dev/null 2>&1; then
  alive=1
fi

if [ "$alive" -eq 1 ]; then
  if [ "$dead_since" -ne 0 ]; then
    if [ "$DRY" != "1" ]; then
      echo "$(date '+%Y-%m-%d %H:%M:%S') poller recovered (was dead since $(date -d @"$dead_since" '+%H:%M:%S'))" >> "$LOGF"
    fi
    log "poller recovered" "{\"dead_since\": $dead_since}"
  fi
  save_state 0 0
  silent "poller alive" '{}'
  exit 0
fi

# Poller is dead.
if [ "$dead_since" -eq 0 ]; then
  dead_since=$NOW
fi

if [ "$DRY" = "1" ]; then
  silent "dry run: poller dead, restart skipped" "{\"dead_since\": $dead_since}"
  exit 0
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') poller dead (since $(date -d @"$dead_since" '+%H:%M:%S')), running install-service.sh" >> "$LOGF"
bash "$INSTALL" >> "$LOGF" 2>&1 || true
sleep 2

if systemctl is-active --quiet tgbot-poller.service 2>/dev/null && pgrep -f "workspace/tgbot/poller.py" >/dev/null 2>&1; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') restart verified: service active, poller process running" >> "$LOGF"
  log "poller restarted by liveness script" "{\"dead_since\": $dead_since}"
  save_state 0 0
  silent "poller was dead, restarted and verified in-script" '{}'
  exit 0
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') restart attempt FAILED, will retry next poll" >> "$LOGF"
save_state "$dead_since" "$escalated"
downtime=$(( NOW - dead_since ))
if [ "$downtime" -ge 3600 ] && [ "$escalated" -eq 0 ]; then
  save_state "$dead_since" 1
  wake "Telegram poller has been dead for over an hour despite repeated in-script restarts" "{\"dead_since\": $dead_since, \"downtime_secs\": $downtime}"
  exit 0
fi
silent "poller dead, restart failed, retrying next poll" "{\"downtime_secs\": $downtime}"
