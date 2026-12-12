"""doctor.py: every row must be a fact about this host, and a blocker must block."""

from __future__ import annotations

import os
import sys

import statefile


def run(monkeypatch):
    import doctor
    monkeypatch.setattr(sys, "argv", ["doctor.py"])
    return doctor.main()


def test_missing_config_is_a_blocker(bridge, monkeypatch, capsys):
    rc = run(monkeypatch)
    out = capsys.readouterr().out
    assert rc == 1
    assert "config.file" in out
    assert "init_env.py --write" in out


def test_table_shape_and_exit_zero_when_configured(bridge, monkeypatch, capsys):
    """Exit 0 with a complete config; no token means doctor still reports a blocker,
    so this test supplies a credential directory instead of a 0600 file."""
    statefile.atomic_write_text(bridge.ENV_FILE,
                                "CHAT_ID=-1006000000000\nOWNER_ID=111\nALLOW_BOT_IDS=222\n")
    cred = bridge.STATE_DIR + ".creds"
    os.makedirs(cred, exist_ok=True)
    open(os.path.join(cred, bridge.TOKEN_CREDENTIAL_ID), "w").write("1:TEST")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", cred)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemctl")
    rc = run(monkeypatch)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "CHECK" in out and "config.ids_numeric" in out


def test_username_in_allow_list_is_a_blocker(bridge, monkeypatch, capsys):
    statefile.atomic_write_text(bridge.ENV_FILE,
                                "CHAT_ID=-1006000000000\nOWNER_ID=111\n"
                                "ALLOW_BOT_IDS=@manager\n")
    run(monkeypatch)
    out = capsys.readouterr().out
    assert "config.ids_numeric" in out
    assert "n " in out


def test_token_inside_config_env_is_a_blocker(bridge, monkeypatch, capsys):
    statefile.atomic_write_text(bridge.ENV_FILE,
                                "CHAT_ID=-1006000000000\nOWNER_ID=111\n"
                                "ALLOW_BOT_IDS=222\nLEAK=123456:SECRET\n")
    cred = bridge.STATE_DIR + ".creds2"
    os.makedirs(cred, exist_ok=True)
    open(os.path.join(cred, bridge.TOKEN_CREDENTIAL_ID), "w").write("123456:SECRET")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", cred)
    run(monkeypatch)
    out = capsys.readouterr().out
    assert "token.not_in_config" in out
    assert "ROTATE" in out


def test_stale_certificate_does_not_hide_a_healthy_poller(bridge, monkeypatch, capsys):
    statefile.atomic_write_json(os.path.join(bridge.STATE_DIR, "poller.exit.json"),
                                {"code": 3, "reason": "old"})
    statefile.atomic_write_json(bridge.HEARTBEAT_FILE, {"ts": 1, "offset": 1, "pid": 1})
    rc, detail = None, None
    import doctor
    rc, detail = doctor.check_exit_certificate()
    assert rc is True
    assert "stale" in detail


def test_fresh_certificate_without_heartbeat_is_a_failure(bridge):
    import doctor
    statefile.atomic_write_json(os.path.join(bridge.STATE_DIR, "poller.exit.json"),
                                {"code": 3, "reason": "unauthorized"})
    ok, detail = doctor.check_exit_certificate()
    assert ok is False
    assert "cannot" in detail
