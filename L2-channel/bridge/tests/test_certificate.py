"""B8/B7 seam: a fatal exit must be visible to the watchdog without systemd."""
from __future__ import annotations

import json
import os
import time

import statefile


def test_poller_writes_a_death_certificate(bridge, monkeypatch):
    """On the nohup path there is no systemctl; the certificate is the only signal."""
    import poller
    statefile.atomic_write_json(os.path.join(bridge.STATE_DIR, "poller.exit.json"),
                                {"ts": 1, "code": 3, "reason": "old", "pid": 1})
    # simulate the fatal branch without a network
    poller.record_exit(3, "unauthorized: getUpdates: 404 Not Found")
    cert = statefile.read_json(os.path.join(bridge.STATE_DIR, "poller.exit.json"))
    assert cert["code"] == 3
    assert "404" in cert["reason"]


def test_liveness_reads_the_certificate_as_the_exit_code(bridge, monkeypatch):
    import liveness
    liveness.STATE = os.path.join(bridge.STATE_DIR, "liveness.json")
    statefile.atomic_write_json(os.path.join(bridge.STATE_DIR, "poller.exit.json"),
                                {"ts": int(time.time()), "code": 3,
                                 "reason": "unauthorized", "pid": 1})
    monkeypatch.setattr(liveness.shutil, "which", lambda name: None)
    assert liveness.exit_code() == 3


def test_a_successful_start_clears_the_old_certificate(bridge, monkeypatch):
    """Otherwise a fixed token keeps being reported as dead."""
    path = os.path.join(bridge.STATE_DIR, "poller.exit.json")
    statefile.atomic_write_json(path, {"ts": 1, "code": 3, "reason": "old", "pid": 1})
    src = open(os.path.join(bridge.BASE, "poller.py"), encoding="utf-8").read()
    assert 'os.remove(os.path.join(config.STATE_DIR, "poller.exit.json"))' in src


def test_stale_certificate_does_not_mask_a_healthy_poller(bridge, monkeypatch):
    """A fresh heartbeat outranks an old certificate: the poller obviously runs."""
    import liveness
    liveness.STATE = os.path.join(bridge.STATE_DIR, "liveness.json")
    liveness.LOG = os.path.join(bridge.BASE, "liveness-test2.log")
    statefile.atomic_write_json(os.path.join(bridge.STATE_DIR, "poller.exit.json"),
                                {"ts": 1, "code": 3, "reason": "old", "pid": 1})
    statefile.atomic_write_text(bridge.OFFSET_FILE, "5\n")
    stamp = for_stamp = time.time()
    statefile.atomic_write_json(bridge.HEARTBEAT_FILE,
                                {"ts": int(stamp), "offset": 5, "last_update_id": 4, "pid": 1})
    os.utime(bridge.HEARTBEAT_FILE, (stamp, stamp))
    monkeypatch.setattr(liveness, "proc_alive", lambda: True)
    monkeypatch.setattr("sys.argv", ["liveness", "--json", "--no-restart"])
    assert liveness.main() == 0
