"""install-service.sh: --dry-run must prove what would happen without doing it.

These tests shell out to bash. On a host without a POSIX bash they are skipped,
and that skip is a platform fact, not a TODO: the script only ever runs on POSIX.

Windows note: `bash` on PATH is often the WSL stub, which speaks UTF-16 and fails
on Windows paths. Git's bash behaves like the deployment host, so it is preferred
explicitly.
"""
from __future__ import annotations

import os
import shutil
import subprocess

import pytest

BRIDGE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

CANDIDATES = [
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
    "/bin/bash",
    "/usr/bin/bash",
]


def find_bash() -> str | None:
    for path in CANDIDATES:
        if os.path.exists(path):
            return path
    found = shutil.which("bash")
    if found and "WindowsApps" not in found:  # the WSL stub is not usable here
        return found
    return None


BASH = find_bash()


def bash(*args, env_extra=None):
    env = dict(os.environ)
    env["FLEET_BRIDGE_DIR"] = BRIDGE
    env.update(env_extra or {})
    return subprocess.run([BASH, os.path.join(BRIDGE, "install-service.sh"), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, timeout=60)


def posix(path) -> str:
    return str(path).replace("\\", "/")


pytestmark = pytest.mark.skipif(not BASH, reason="no POSIX bash on this host")


def test_dry_run_writes_nothing(tmp_path):
    """The unit dir must stay untouched; that is the whole promise of --dry-run."""
    home = tmp_path / "home"
    home.mkdir()
    before = sorted(p.name for p in home.iterdir())
    result = bash("--dry-run", env_extra={"HOME": posix(home)})
    assert result.returncode == 0, result.stderr
    assert "dry run" in result.stdout
    assert "would write" in result.stdout
    assert sorted(p.name for p in home.iterdir()) == before


def test_dry_run_quotes_paths_with_spaces():
    """This repo lives under a path with a space; unquoted ExecStart is a unit fault."""
    result = bash("--dry-run")
    assert result.returncode == 0, result.stderr
    exec_lines = [ln for ln in result.stdout.splitlines() if ln.startswith("ExecStart=")]
    assert exec_lines, result.stdout
    for line in exec_lines:
        assert '"/' in line, f"ExecStart is unquoted: {line}"
        assert line.count('"') >= 4, f"every argument must be quoted: {line}"


def test_dry_run_never_targets_etc():
    result = bash("--dry-run")
    assert "/etc/systemd" not in result.stdout


def test_help_lists_uninstall_and_dry_run():
    result = bash("--help")
    assert result.returncode == 0
    assert "--dry-run" in result.stdout
    assert "uninstall" in result.stdout


def test_uninstall_keeps_the_token_and_config(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    unit_dir = home / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    for name in ("tgbot-poller.service", "tgbot-liveness.service", "tgbot-liveness.timer"):
        (unit_dir / name).write_text("stub\n")
    token = tmp_path / ".token"
    token.write_text("1:TOKEN")
    result = bash("uninstall", env_extra={"HOME": posix(home),
                                          "FLEET_BRIDGE_DIR": posix(tmp_path)})
    assert result.returncode == 0, result.stderr
    assert not (unit_dir / "tgbot-poller.service").exists()
    assert token.exists(), "uninstall must never delete the token"
    assert "kept" in result.stdout


def test_missing_python_is_a_clear_error():
    result = bash("--dry-run", env_extra={"FLEET_PYTHON": "python-does-not-exist-xyz"})
    assert result.returncode == 2
    assert "FLEET_PYTHON" in result.stdout
