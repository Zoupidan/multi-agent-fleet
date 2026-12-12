"""B7: liveness is heartbeat/offset freshness, not `pgrep`."""
from __future__ import annotations

import json
import os
import time

import statefile


def beat(config, pid=1, age_s=0):
    statefile.atomic_write_json(config.HEARTBEAT_FILE, {
        "ts": int(time.time()) - age_s, "offset": 5, "last_update_id": 4, "pid": pid,
    })
    # the age is derived from mtime, so set that explicitly
    stamp = time.time() - age_s
    os.utime(config.HEARTBEAT_FILE, (stamp, stamp))


def run(config, monkeypatch, *extra, no_restart=True):
    import liveness
    liveness.LOG = os.path.join(config.BASE, "liveness-test.log")
    liveness.STATE = os.path.join(config.STATE_DIR, "liveness.json")
    argv = ["liveness", "--json", *(["--no-restart"] if no_restart else []), *extra]
    monkeypatch.setattr("sys.argv", argv)
    return liveness.main()


def test_fresh_heartbeat_is_healthy(bridge, monkeypatch, capsys, tmp_path):
    statefile.atomic_write_text(bridge.OFFSET_FILE, "5\n")
    beat(bridge, age_s=5)
    assert run(bridge, monkeypatch) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "healthy"


def test_proc_alive_never_signals_the_pid(bridge, monkeypatch):
    """A liveness probe must not be a kill switch.

    On Windows `os.kill(pid, 0)` calls TerminateProcess. Using it as a probe made
    acceptance.py terminate itself with exit code 0 and no traceback, after
    PASS 4. If this test ever regresses on Windows, the test run dies here.
    """
    import liveness
    statefile.atomic_write_json(bridge.HEARTBEAT_FILE, {"pid": os.getpid(), "ts": 0})
    monkeypatch.setattr(liveness.shutil, "which", lambda name: None)
    assert liveness.proc_alive() is True


def test_proc_alive_reports_a_dead_pid(bridge, monkeypatch):
    import liveness
    statefile.atomic_write_json(bridge.HEARTBEAT_FILE, {"pid": 999999, "ts": 0})
    monkeypatch.setattr(liveness.shutil, "which", lambda name: None)
    assert liveness.proc_alive() is False


def test_process_up_but_heartbeat_stale_is_a_stall(bridge, monkeypatch, capsys):
    """The exact false-negative the old `systemctl && pgrep` check had."""
    statefile.atomic_write_text(bridge.OFFSET_FILE, "5\n")
    beat(bridge, age_s=600)
    monkeypatch.setattr("liveness.proc_alive", lambda: True)
    rc = run(bridge, monkeypatch, "--dry")
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "stalled"
    assert any("heartbeat_age" in r for r in report["reasons"])
    assert report["action"] == "would_restart"


def test_no_heartbeat_at_all_is_a_stall(bridge, monkeypatch, capsys):
    statefile.atomic_write_text(bridge.OFFSET_FILE, "5\n")
    assert run(bridge, monkeypatch, "--dry") == 0
    report = json.loads(capsys.readouterr().out)
    assert "no_heartbeat" in report["reasons"]


def test_offset_regression_is_a_stall(bridge, monkeypatch, capsys):
    statefile.atomic_write_json(os.path.join(bridge.STATE_DIR, "liveness.json"),
                                {"last_offset": 900})
    statefile.atomic_write_text(bridge.OFFSET_FILE, "10\n")
    beat(bridge, age_s=5)
    run(bridge, monkeypatch, "--dry")
    report = json.loads(capsys.readouterr().out)
    assert any("offset_regressed" in r for r in report["reasons"])


def test_auth_exit_code_wakes_instead_of_restarting(bridge, monkeypatch, capsys):
    """A revoked token cannot be fixed by restarting; 511 restarts hide it."""
    statefile.atomic_write_text(bridge.OFFSET_FILE, "5\n")
    beat(bridge, age_s=900)
    monkeypatch.setattr("liveness.exit_code", lambda: 3)
    rc = run(bridge, monkeypatch)
    report = json.loads(capsys.readouterr().out)
    assert rc == 4
    assert report["action"] == "auth_fault_wake"


def test_escalates_only_after_window(bridge, monkeypatch, capsys):
    statefile.atomic_write_text(bridge.OFFSET_FILE, "5\n")
    beat(bridge, age_s=900)
    statefile.atomic_write_json(os.path.join(bridge.STATE_DIR, "liveness.json"),
                                {"dead_since": int(time.time()) - 60})
    monkeypatch.setattr("liveness.exit_code", lambda: None)
    monkeypatch.setattr("liveness.restart", lambda: False)
    rc = run(bridge, monkeypatch, no_restart=False)
    assert rc == 0, "inside the window it must stay silent"


def test_escalation_returns_nonzero_past_window(bridge, monkeypatch, capsys):
    statefile.atomic_write_text(bridge.OFFSET_FILE, "5\n")
    beat(bridge, age_s=900)
    statefile.atomic_write_json(os.path.join(bridge.STATE_DIR, "liveness.json"),
                                {"dead_since": int(time.time()) - 7200})
    monkeypatch.setattr("liveness.exit_code", lambda: None)
    monkeypatch.setattr("liveness.restart", lambda: False)
    rc = run(bridge, monkeypatch, no_restart=False)
    report = json.loads(capsys.readouterr().out)
    assert rc == 5
    assert report["action"] == "restart_failed"
