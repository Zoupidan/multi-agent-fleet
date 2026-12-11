#!/bin/bash
# Reinstall + (re)start the Telegram long-poll listener.
# Run from the bridge directory; BRIDGE_DIR defaults to this script's folder.
# Why this exists: /etc/systemd/system does NOT survive this VM's reboots
# (proven 2026-11-26: the VM rebooted ~11:48 UTC, the unit built on 2026-11-25
# was gone, and the poller had been dead since, missing 23 group messages).
# This script lives in the workspace, which DOES persist across reboots,
# so any agent (or the hourly watchdog cron) can restore the listener with one call.
# Idempotent: safe to run when the service is already active.
set -e
BRIDGE_DIR="${BRIDGE_DIR:-$(cd "$(dirname "$0")" && pwd)}"
cat > /etc/systemd/system/tgbot-poller.service <<EOF
[Unit]
Description=Telegram fleet bot long-poll listener
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=$BRIDGE_DIR
ExecStart=/usr/bin/python3 $BRIDGE_DIR/poller.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable tgbot-poller.service
if systemctl is-active --quiet tgbot-poller.service; then
  echo "tgbot-poller already active"
else
  systemctl start tgbot-poller.service
fi
systemctl is-active tgbot-poller.service
tail -2 "$BRIDGE_DIR/poller.log"
