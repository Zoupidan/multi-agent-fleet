#!/usr/bin/env bash
# Install / repair the poller and the liveness timer.
#
# What was wrong before (B8)
# --------------------------
#   * the unit was written to /etc/systemd/system, and the repo's own doc says
#     /etc is ephemeral on this VM (2026-11-26: reboot wiped it, the poller died,
#     23 group messages were lost);
#   * the service ran as User=root executing a script that the agent can edit;
#   * when the write failed, `|| true` swallowed it and the watchdog retried
#     forever, waking the agent hourly with nothing to fix;
#   * no hook/cron registration existed for the 5s hook or the 30s watchdog, so
#     "30 second self-heal" was never installed by this repo.
#
# What this does
# --------------
#   1. systemd --user  (preferred: survives as long as the user manager lives,
#      no root, no /etc)
#   2. nohup          (fallback: no systemd at all, e.g. inside a container)
#   3. start it, verify a fresh heartbeat, print one line, exit with a real code
#
# It never writes to /etc. If you want the *system* unit variant (root token +
# LoadCredential + User=fleetbot), use deploy/tgbot-poller.system.service as a
# template and install it by hand as root -- that step is deliberately not
# automated from inside the agent's shell.

set -uo pipefail

BRIDGE_DIR="${FLEET_BRIDGE_DIR:-$(cd "$(dirname "$0")" && pwd)}"
PY="${FLEET_PYTHON:-python3}"
MODE="auto"
for arg in "$@"; do
  case "$arg" in
    --user) MODE="user" ;;
    --nohup) MODE="nohup" ;;
  esac
done

log() { printf '%s\n' "$*"; }

if [ ! -f "$BRIDGE_DIR/poller.py" ]; then
  log "install: $BRIDGE_DIR/poller.py not found"
  exit 2
fi
cd "$BRIDGE_DIR" || exit 2

mkdir -p "$BRIDGE_DIR/state"

heartbeat_fresh() {
  local hb="$BRIDGE_DIR/poller.heartbeat"
  [ -f "$hb" ] || return 1
  local now mtime age
  now=$(date +%s)
  mtime=$(date -r "$hb" +%s 2>/dev/null || stat -c %Y "$hb" 2>/dev/null || echo 0)
  age=$(( now - mtime ))
  [ "$age" -lt 120 ]
}

pid_alive() {
  local pidfile="$BRIDGE_DIR/state/poller.pid"
  [ -f "$pidfile" ] || return 1
  local pid
  pid=$(cat "$pidfile" 2>/dev/null || echo "")
  case "$pid" in ''|*[!0-9]*) return 1 ;; esac
  kill -0 "$pid" 2>/dev/null
}

have_systemd_user() {
  command -v systemctl >/dev/null 2>&1 || return 1
  systemctl --user show-environment >/dev/null 2>&1
}

install_user_units() {
  local unit_dir="$HOME/.config/systemd/user"
  mkdir -p "$unit_dir"
  cat > "$unit_dir/tgbot-poller.service" <<EOF
[Unit]
Description=Telegram fleet bot long-poll listener
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$BRIDGE_DIR
Environment=FLEET_BRIDGE_DIR=$BRIDGE_DIR
ExecStart=$(command -v "$PY" || echo /usr/bin/python3) $BRIDGE_DIR/poller.py
Restart=always
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
# The token comes from $BRIDGE_DIR/.token (0600) or from the credentials
# directory if this unit is installed as a system unit with LoadCredential.
# Nothing in this unit file contains the token.

[Install]
WantedBy=default.target
EOF

  cat > "$unit_dir/tgbot-liveness.service" <<EOF
[Unit]
Description=Telegram fleet poller liveness check
After=tgbot-poller.service

[Service]
Type=oneshot
WorkingDirectory=$BRIDGE_DIR
Environment=FLEET_BRIDGE_DIR=$BRIDGE_DIR
ExecStart=$(command -v "$PY" || echo /usr/bin/python3) $BRIDGE_DIR/liveness.py
EOF

  cat > "$unit_dir/tgbot-liveness.timer" <<'EOF'
[Unit]
Description=Run the Telegram fleet liveness check every 30 seconds

[Timer]
OnCalendar=*:*:00/30
AccuracySec=1s
Unit=tgbot-liveness.service
Persistent=false

[Install]
WantedBy=timers.target
EOF

  systemctl --user daemon-reload || return 1
  systemctl --user enable --now tgbot-poller.service || return 1
  systemctl --user enable --now tgbot-liveness.timer || return 1

  # User units only run while the user manager is active; for a headless cell
  # this is what keeps them alive across logout.
  if command -v loginctl >/dev/null 2>&1; then
    loginctl enable-linger "$(id -un)" 2>/dev/null || \
      log "note: could not enable linger (needs privileges); units stop at logout"
  fi
  return 0
}

install_nohup() {
  local pidfile="$BRIDGE_DIR/state/poller.pid"
  local out="$BRIDGE_DIR/poller.log"
  if pid_alive && heartbeat_fresh; then
    log "install: nohup poller already running (pid $(cat "$pidfile"))"
    return 0
  fi
  if pid_alive; then
    kill "$(cat "$pidfile")" 2>/dev/null || true
    sleep 1
  fi
  nohup "$PY" "$BRIDGE_DIR/poller.py" >> "$out" 2>&1 &
  echo $! > "$pidfile"
  sleep 2
  if pid_alive; then
    return 0
  fi
  log "install: nohup start failed; see $out"
  return 1
}

verify() {
  local i
  for i in $(seq 1 20); do
    if heartbeat_fresh; then
      return 0
    fi
    sleep 1
  done
  return 1
}

case "$MODE" in
  user)
    install_user_units || { log "install: systemd --user install failed"; exit 1; }
    ;;
  nohup)
    install_nohup || exit 1
    ;;
  auto)
    if have_systemd_user; then
      if ! install_user_units; then
        log "install: systemd --user path failed, falling back to nohup"
        install_nohup || exit 1
      fi
    else
      install_nohup || exit 1
    fi
    ;;
esac

if ! verify; then
  log "install: poller started but no fresh heartbeat within 20s"
  exit 3
fi

log "install: poller up, heartbeat fresh, mode=$MODE"
exit 0
