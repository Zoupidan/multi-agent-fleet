"""Root-owned checks for fleet.config / fleet.cli lazy dispatch."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from fleet import cli as fleet_cli
from fleet import config


def test_account_names_are_path_and_windows_safe(tmp_path):
    assert config.normalize_account("main") == "main"
    assert config.normalize_account("alt-1_A") == "alt-1_A"
    assert config.cookie_path("main", tmp_path) == tmp_path / "auth" / "muse.cookies.json"
    assert config.cookie_path("alt", tmp_path) == tmp_path / "auth" / "alt.cookies.json"
    assert config.gateway_cache_path("main", tmp_path).name == "gateway.json"
    assert config.gateway_cache_path("alt", tmp_path).name == "gateway-alt.json"
    assert config.normalize_account("") == "main"
    for bad in ("../escape", "a/b", "a\\b", "alt.", "alt..", "CON", "nul", "com1", "..", "has space"):
        with pytest.raises(ValueError):
            config.normalize_account(bad)


def test_top_level_help_does_not_import_any_domain(monkeypatch, capsys):
    def boom(name, *a, **k):  # noqa: ANN001
        raise AssertionError(f"should not import {name}")

    monkeypatch.setattr(fleet_cli.importlib, "import_module", boom)
    assert fleet_cli.main(["--help"]) == 0
    out = capsys.readouterr().out
    for domain in config.DOMAINS:
        assert domain in out
    assert fleet_cli.main([]) == 2


def test_main_only_imports_selected_domain(monkeypatch):
    imported: list[str] = []

    class Mod:
        @staticmethod
        def register(parser):  # noqa: ANN001
            p = parser.add_subparsers(dest="cmd", required=True)
            sp = p.add_parser("ping")
            sp.set_defaults(handler=lambda ns: 7)

    def fake_import(name, *a, **k):
        imported.append(name)
        assert name == "fleet.tune.commands"
        return Mod

    monkeypatch.setattr(fleet_cli.importlib, "import_module", fake_import)
    assert fleet_cli.main(["tune", "ping"]) == 7
    assert imported == ["fleet.tune.commands"]


def test_unknown_domain_is_clean_error(capsys):
    assert fleet_cli.main(["nosuch"]) == 2
    assert "未知模块" in capsys.readouterr().err


def test_offline_commands_work_without_crypto_or_websockets():
    """A broken optional runtime must not take down offline diagnostics."""
    root = Path(__file__).resolve().parent.parent
    code = "\n".join(
        [
            "import sys",
            "for m in ('cryptography', 'websockets', 'curl_cffi'):",
            "    sys.modules[m] = None",
            "from fleet import cli",
            "assert cli.main(['init', 'status', '--json']) in (0, 1)",
            "assert cli.main(['tune', 'blocks', '--json']) == 0",
            "assert cli.main(['collab', 'status', '--json']) == 0",
            "print('OFFLINE_OK')",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "OFFLINE_OK" in proc.stdout
