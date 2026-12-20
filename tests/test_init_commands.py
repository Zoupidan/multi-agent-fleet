from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from fleet import cli as fleet_cli
from fleet import config
from fleet.init import commands as init_commands
from fleet.init import service

_REAL_IMPORT_MODULE = fleet_cli.importlib.import_module


class _StubCommands:
    @staticmethod
    def register(parser):
        return None


def _run_cli(monkeypatch, argv: list[str]) -> int:
    def fake_import(name, *args, **kwargs):
        if name == "fleet.init.commands":
            return init_commands
        if name.startswith("fleet.") and name.endswith(".commands"):
            return _StubCommands
        return _REAL_IMPORT_MODULE(name, *args, **kwargs)

    monkeypatch.setattr(fleet_cli.importlib, "import_module", fake_import)
    return fleet_cli.main(argv)


def _write_state(
    tmp_path: Path,
    monkeypatch,
    account: str = "main",
    *,
    valid_cookie: bool = True,
) -> Path:
    state = tmp_path / "state"
    (state / "auth").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))
    if valid_cookie:
        path = config.cookie_path(account, state)
        path.write_text(
            json.dumps(
                {
                    "cookies": [
                        {"name": "hatch_sess", "value": "SENSITIVE_CLI_COOKIE"},
                        {"name": "hatch_gw", "value": "SENSITIVE_CLI_GW"},
                    ]
                }
            ),
            encoding="utf-8",
        )
    return state


def _value_after(args: list[str], option: str) -> str:
    index = args.index(option)
    return args[index + 1]


def test_status_json_offline_with_synthetic_state(tmp_path, monkeypatch, capsys):
    _write_state(tmp_path, monkeypatch)

    rc = _run_cli(monkeypatch, ["init", "status", "--json"])
    out = capsys.readouterr().out
    data = json.loads(out)

    assert rc == 0
    assert data["ok"] is True
    assert data["mode"] == "status"
    assert data["account"] == "main"
    assert isinstance(data["checks"], list) and data["checks"]
    assert isinstance(data["summary"], dict)
    assert "SENSITIVE_CLI_COOKIE" not in out


def test_status_missing_cookie_returns_nonzero_valid_json(tmp_path, monkeypatch, capsys):
    _write_state(tmp_path, monkeypatch, valid_cookie=False)

    rc = _run_cli(monkeypatch, ["init", "status", "--account", "alt", "--json"])
    data = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert data["ok"] is False
    assert data["account"] == "alt"
    assert data["account_state"]["cookie"]["exists"] is False


def test_doctor_offline_json_stays_offline(tmp_path, monkeypatch, capsys):
    _write_state(tmp_path, monkeypatch)
    called = False

    def _unexpected_load():
        nonlocal called
        called = True
        raise AssertionError("doctor without --live must not load WorkClient")

    monkeypatch.setattr(service, "_load_work_client", _unexpected_load)

    rc = _run_cli(monkeypatch, ["init", "doctor", "--json"])
    out = capsys.readouterr().out
    data = json.loads(out)

    assert rc == 0
    assert data["ok"] is True
    assert data["mode"] == "doctor"
    assert data["live_requested"] is False
    assert "live" not in data
    assert called is False


def test_doctor_live_success_json(tmp_path, monkeypatch, capsys):
    _write_state(tmp_path, monkeypatch)

    class FakeClient:
        def __init__(self, account="main"):
            self.account = account

        async def connect(self):
            return None

        async def identity(self):
            return {
                "ok": True,
                "result": {"name": "Muse", "token": "SENSITIVE_IDENTITY_CLI"},
            }

        async def close(self):
            return None

    monkeypatch.setattr(service, "_load_work_client", lambda: FakeClient)

    rc = _run_cli(monkeypatch, ["init", "doctor", "--live", "--json"])
    out = capsys.readouterr().out
    data = json.loads(out)

    assert rc == 0
    assert data["ok"] is True
    assert data["live_requested"] is True
    assert data["live"]["ok"] is True
    assert data["live"]["name"] == "Muse"
    live_checks = [c for c in data["checks"] if c["id"] == "live.identity"]
    assert len(live_checks) == 1
    assert live_checks[0]["status"] == "pass"
    assert "SENSITIVE_IDENTITY_CLI" not in out


def test_doctor_live_failure_returns_nonzero_and_redacts(tmp_path, monkeypatch, capsys):
    _write_state(tmp_path, monkeypatch)

    class FailingClient:
        def __init__(self, account="main"):
            self.account = account

        async def connect(self):
            raise RuntimeError("https://host.invalid/x?token=SENSITIVE_LIVE_CLI")

        async def identity(self):
            return {"name": "never reached"}

        async def close(self):
            return None

    monkeypatch.setattr(service, "_load_work_client", lambda: FailingClient)

    rc = _run_cli(monkeypatch, ["init", "doctor", "--live", "--json"])
    out = capsys.readouterr().out
    data = json.loads(out)

    assert rc == 1
    assert data["ok"] is False
    assert data["live"]["error_kind"] == "connect_failed"
    assert "SENSITIVE_LIVE_CLI" not in out
    assert "host.invalid" not in out
    live_check = next(c for c in data["checks"] if c["id"] == "live.identity")
    assert live_check["status"] == "fail"


def test_login_delegates_to_login_py_with_account_out(tmp_path, monkeypatch):
    state = _write_state(tmp_path, monkeypatch, account="alt", valid_cookie=False)
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 7)

    monkeypatch.setattr(init_commands.subprocess, "run", fake_run)

    rc = _run_cli(
        monkeypatch,
        [
            "init",
            "login",
            "--account",
            "alt",
            "--email",
            "user@example.com",
            "--code",
            "123456",
            "--no-banner",
        ],
    )
    command = captured["command"]
    kwargs = captured["kwargs"]

    assert rc == 7
    assert command[0] == sys.executable
    assert Path(command[1]) == config.REPO_ROOT / "onboard" / "tools" / "login.py"
    assert _value_after(command, "--email") == "user@example.com"
    assert _value_after(command, "--code") == "123456"
    assert "--no-banner" in command
    assert "--account" not in command
    assert command.count("--out") == 1
    assert _value_after(command, "--out") == str(config.cookie_path("alt", state))
    assert kwargs["cwd"] == str(config.REPO_ROOT)
    assert "capture_output" not in kwargs
    assert "stdout" not in kwargs
    assert "stderr" not in kwargs


def test_login_check_flag_is_forwarded_once(tmp_path, monkeypatch):
    state = _write_state(tmp_path, monkeypatch, valid_cookie=False)
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(init_commands.subprocess, "run", fake_run)

    rc = _run_cli(monkeypatch, ["init", "login", "--check"])
    command = captured["command"]

    assert rc == 0
    assert command.count("--check") == 1
    assert _value_after(command, "--out") == str(config.cookie_path("main", state))


def test_login_account_after_other_args_and_unknown_passthrough(tmp_path, monkeypatch):
    state = _write_state(tmp_path, monkeypatch, account="alt", valid_cookie=False)
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(init_commands.subprocess, "run", fake_run)

    rc = _run_cli(
        monkeypatch,
        [
            "init",
            "login",
            "--email",
            "user@example.com",
            "--account",
            "alt",
            "--future-login-option",
            "value",
        ],
    )
    command = captured["command"]

    assert rc == 0
    assert "--account" not in command
    assert _value_after(command, "--out") == str(config.cookie_path("alt", state))
    assert "--future-login-option" in command
    assert command[command.index("--future-login-option") + 1] == "value"


def test_login_explicit_out_is_not_overridden(tmp_path, monkeypatch):
    _write_state(tmp_path, monkeypatch, valid_cookie=False)
    custom_out = tmp_path / "custom.cookies.json"
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(init_commands.subprocess, "run", fake_run)

    rc = _run_cli(
        monkeypatch,
        ["init", "login", "--account", "alt", "--out", str(custom_out)],
    )

    assert rc == 0
    assert captured["command"].count("--out") == 1
    assert _value_after(captured["command"], "--out") == str(custom_out)


def test_login_rejects_bad_account_before_subprocess(tmp_path, monkeypatch, capsys):
    _write_state(tmp_path, monkeypatch, valid_cookie=False)
    called = False

    def fake_run(command, **kwargs):
        nonlocal called
        called = True
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(init_commands.subprocess, "run", fake_run)

    rc = _run_cli(monkeypatch, ["init", "login", "--account", "../escape"])
    captured = capsys.readouterr()

    assert rc == 2
    assert called is False
    assert "非法账号" in captured.err


def test_check_delegates_to_verify_with_cookie_file(tmp_path, monkeypatch):
    state = _write_state(tmp_path, monkeypatch, account="alt", valid_cookie=False)
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(init_commands.subprocess, "run", fake_run)

    rc = _run_cli(monkeypatch, ["init", "check", "--account", "alt"])
    command = captured["command"]
    kwargs = captured["kwargs"]

    assert rc == 3
    assert command[0] == sys.executable
    assert Path(command[1]) == config.REPO_ROOT / "onboard" / "tools" / "verify.py"
    assert _value_after(command, "--cookie-file") == str(config.cookie_path("alt", state))
    assert kwargs["cwd"] == str(config.REPO_ROOT)
    assert "capture_output" not in kwargs
    assert "stdout" not in kwargs
    assert "stderr" not in kwargs


def test_check_json_wraps_subprocess_result(tmp_path, monkeypatch, capsys):
    state = _write_state(tmp_path, monkeypatch, valid_cookie=False)
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, stdout="checks ok\n", stderr="")

    monkeypatch.setattr(init_commands.subprocess, "run", fake_run)

    rc = _run_cli(monkeypatch, ["init", "check", "--json"])
    data = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert data["ok"] is True
    assert data["account"] == "main"
    assert data["returncode"] == 0
    assert "checks ok" in data["stdout"]
    assert _value_after(captured["command"], "--cookie-file") == str(
        config.cookie_path("main", state)
    )
    assert captured["kwargs"].get("capture_output") is True


def test_check_rejects_bad_account_before_subprocess(tmp_path, monkeypatch, capsys):
    _write_state(tmp_path, monkeypatch, valid_cookie=False)
    called = False

    def fake_run(command, **kwargs):
        nonlocal called
        called = True
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(init_commands.subprocess, "run", fake_run)

    rc = _run_cli(monkeypatch, ["init", "check", "--account", "../escape"])
    captured = capsys.readouterr()

    assert rc == 2
    assert called is False
    assert "非法账号" in captured.err
