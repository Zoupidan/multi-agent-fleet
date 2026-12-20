"""fleet.collab 命令行测试：真实解析 register(), 委托类脚本全部 mock，不联网/不写 L2。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from fleet.collab import commands as collab_commands
from fleet.collab import service as collab_service
from fleet.collab import role_catalog as service_role_catalog
from fleet.collab.service import REQUIRED_SCRIPTS, bridge_dir, bridge_status

DOC_RELATIVES = [
    "L5-fleet/README.md",
    "L2-channel/telegram-bridge.md",
    "L3-automation/README.md",
    "quickstart/README.md",
]


def _write(path: Path, text: str = "# fake\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_parser() -> argparse.ArgumentParser:
    """按 fleet.cli.build_parser 的方式挂上 collab 域，但不 import 其他队友的域。"""
    parser = argparse.ArgumentParser(prog="python -m fleet")
    domains = parser.add_subparsers(dest="domain")
    dp = domains.add_parser("collab", help="协同")
    collab_commands.register(dp)
    return parser


def _run(argv, capsys):
    ns = _build_parser().parse_args(["collab", *argv])
    assert ns.domain == "collab"
    assert getattr(ns, "handler", None) is not None
    rc = ns.handler(ns)
    captured = capsys.readouterr()
    return (0 if rc is None else int(rc)), captured.out, captured.err


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def test_status_json_real_repo(capsys):
    rc, out, err = _run(["status", "--json"], capsys)
    assert rc == 0
    assert err == ""
    data = json.loads(out)
    assert data == bridge_status()
    assert data["bridge_dir_exists"] is True
    assert data["scripts_complete"] is True
    assert data["missing_scripts"] == []
    assert isinstance(data["config_env_exists"], bool)
    assert isinstance(data["token_file_count"], int)


def test_status_missing_root_is_informational_and_exits_zero(tmp_path, capsys):
    rc, out, err = _run(["status", "--root", str(tmp_path), "--json"], capsys)
    assert rc == 0
    assert err == ""
    data = json.loads(out)
    assert data["bridge_dir_exists"] is False
    assert data["scripts_complete"] is False
    assert data["missing_scripts"] == list(REQUIRED_SCRIPTS)
    assert data["config_env_exists"] is False
    assert data["token_file_count"] == 0
    assert data["tests_file_count"] == 0

    rc, out, err = _run(["status", "--root", str(tmp_path)], capsys)
    assert rc == 0
    assert err == ""
    assert "未找到桥目录" in out
    assert str(tmp_path) in out
    assert "未运行任何脚本" in out
    assert not bridge_dir(tmp_path).exists()


def test_status_unconfigured_bridge_explains_but_exits_zero(tmp_path, capsys):
    bridge = bridge_dir(tmp_path)
    bridge.mkdir(parents=True)
    for name in REQUIRED_SCRIPTS:
        _write(bridge / name)

    rc, out, err = _run(["status", "--root", str(tmp_path)], capsys)
    assert rc == 0
    assert err == ""
    assert "齐全" in out
    assert "config.env" in out and "尚未配置" in out
    assert ".token/.token.*" in out and "未发现" in out
    assert "仅计数" in out

    rc, out, err = _run(["status", "--root", str(tmp_path), "--json"], capsys)
    assert rc == 0
    data = json.loads(out)
    assert data["bridge_dir_exists"] is True
    assert data["scripts_complete"] is True
    assert data["config_env_exists"] is False
    assert data["token_file_count"] == 0
    assert data["deploy_dir_exists"] is False
    assert data["cell_dir_exists"] is False


def test_status_missing_scripts_explains_but_exits_zero(tmp_path, capsys):
    bridge = bridge_dir(tmp_path)
    bridge.mkdir(parents=True)
    _write(bridge / "doctor.py")

    rc, out, err = _run(["status", "--root", str(tmp_path)], capsys)
    assert rc == 0
    assert err == ""
    assert "缺失" in out
    assert "acceptance.py" in out
    assert "poller.py" in out
    rc, out, err = _run(["status", "--root", str(tmp_path), "--json"], capsys)
    assert rc == 0
    data = json.loads(out)
    assert data["scripts"]["doctor.py"] is True
    assert data["scripts"]["acceptance.py"] is False
    assert data["scripts_complete"] is False
    assert "acceptance.py" in data["missing_scripts"]


# ---------------------------------------------------------------------------
# roles
# ---------------------------------------------------------------------------


def test_roles_json_real_repo(capsys):
    rc, out, err = _run(["roles", "--json"], capsys)
    assert rc == 0
    assert err == ""
    catalog = json.loads(out)
    assert [r["role"] for r in catalog["roles"]] == ["Owner", "Manager", "Member"]
    assert {d["relative"] for d in catalog["docs"]} == set(DOC_RELATIVES)
    for doc in catalog["docs"]:
        assert Path(doc["path"]).is_file()
    assert catalog["missing"] == []


def test_roles_human_lists_roles_and_only_existing_paths(capsys):
    rc, out, err = _run(["roles"], capsys)
    assert rc == 0
    assert err == ""
    for token in ("Owner", "Manager", "Member", "L5-fleet"):
        assert token in out
    catalog = service_role_catalog()
    for doc in catalog["docs"]:
        assert doc["path"] in out
    assert "未找到" not in out


def test_roles_only_lists_existing_docs_in_tmp_root(tmp_path, capsys):
    _write(tmp_path / "quickstart" / "README.md", "fake body")
    rc, out, err = _run(["roles", "--root", str(tmp_path), "--json"], capsys)
    assert rc == 0
    catalog = json.loads(out)
    assert [d["relative"] for d in catalog["docs"]] == ["quickstart/README.md"]
    assert all(Path(d["path"]).is_file() for d in catalog["docs"])
    assert catalog["missing"] == [r for r in DOC_RELATIVES if r != "quickstart/README.md"]

    rc, out, err = _run(["roles", "--root", str(tmp_path)], capsys)
    assert rc == 0
    assert str(tmp_path / "quickstart" / "README.md") in out
    # 不存在的文档不给出完整路径，只在“未找到”提示里出现相对路径。
    assert str(tmp_path / "L5-fleet" / "README.md") not in out
    assert "L5-fleet/README.md" in out


# ---------------------------------------------------------------------------
# 委托命令：mock run_bridge_command，验证透传与退出码
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv,expected_name,expected_args",
    [
        (["doctor"], "doctor", []),
        (["doctor", "--verbose", "--format", "json"], "doctor", ["--verbose", "--format", "json"]),
        (["accept"], "accept", []),
        (["accept", "--verbose", "--keep"], "accept", ["--verbose", "--keep"]),
        (["init-env", "--write", "--token-credential"], "init-env", ["--write", "--token-credential"]),
        (["telegram-send", "--probe"], "send", ["--probe"]),
        (["telegram-send", "--", "hello world", "12345"], "send", ["hello world", "12345"]),
        (["telegram-send", "--", "--probe"], "send", ["--probe"]),
        (["telegram-send", "--", "-leading-dash"], "send", ["-leading-dash"]),
        (["telegram-send", "hello", "--odd"], "send", ["hello", "--odd"]),
        (["accept", "--", "--verbose"], "accept", ["--verbose"]),
        (["accept", "--verbose", "--bridge-dir", "D"], "accept", ["--verbose", "--bridge-dir", "D"]),
    ],
)
def test_delegated_commands_forward_args_and_exit_code(
    argv, expected_name, expected_args, monkeypatch, capsys
):
    calls = []

    def fake_run(name, extra_args, **kwargs):
        calls.append((name, list(extra_args), kwargs))
        return 9

    monkeypatch.setattr(collab_commands, "run_bridge_command", fake_run)
    rc, out, err = _run(argv, capsys)
    assert rc == 9
    assert calls == [(expected_name, expected_args, {})]
    assert out == "" and err == ""


@pytest.mark.parametrize("cli_name", ["doctor", "accept", "telegram-send", "init-env"])
@pytest.mark.parametrize("code", [0, 1, 2, 3, 5, 7, 124])
def test_delegated_commands_propagate_exit_code(cli_name, code, monkeypatch, capsys):
    monkeypatch.setattr(
        collab_commands, "run_bridge_command", lambda *a, **k: code
    )
    rc, out, err = _run([cli_name], capsys)
    assert rc == code
    assert out == "" and err == ""


def test_patching_service_layer_run_bridge_command_also_reaches_cli(
    monkeypatch, capsys
):
    seen = {}

    def fake_run(name, extra_args, **kwargs):
        seen["name"] = name
        seen["args"] = list(extra_args)
        seen["kwargs"] = kwargs
        return 6

    monkeypatch.setattr(collab_service, "run_bridge_command", fake_run)
    rc, out, err = _run(["accept", "--verbose"], capsys)
    assert rc == 6
    assert seen == {"name": "accept", "args": ["--verbose"], "kwargs": {}}
    assert out == "" and err == ""


def test_bridge_dir_override_before_or_after_subcommand(monkeypatch, capsys, tmp_path):
    calls = []

    def fake_run(name, extra_args, **kwargs):
        calls.append([name, list(extra_args), kwargs])
        return 0

    monkeypatch.setattr(collab_commands, "run_bridge_command", fake_run)
    custom = str(tmp_path / "custom bridge")
    plist = [
        ["--bridge-dir", custom, "doctor"],
        ["doctor", "--bridge-dir", custom],
        ["doctor", f"--bridge-dir={custom}"],
        ["accept", "--bridge-dir", custom, "--verbose"],
    ]
    for argv in plist:
        rc, out, err = _run(argv, capsys)
        assert rc == 0, argv
        assert out == "" and err == ""
    assert calls == [
        ["doctor", [], {"bridge_dir_override": custom}],
        ["doctor", [], {"bridge_dir_override": custom}],
        ["doctor", [], {"bridge_dir_override": custom}],
        ["accept", ["--verbose"], {"bridge_dir_override": custom}],
    ]


def test_delegated_oserror_returns_2_without_traceback(monkeypatch, capsys):
    def raising(*args, **kwargs):
        raise OSError(2, "No such file or directory")

    monkeypatch.setattr(collab_commands, "run_bridge_command", raising)
    rc, out, err = _run(["doctor"], capsys)
    assert rc == 2
    assert out == ""
    assert "无法启动" in err
    assert "Traceback" not in err


# ---------------------------------------------------------------------------
# 帮助、安全命名、register 无副作用
# ---------------------------------------------------------------------------


def test_help_lists_commands_and_telegram_send_warns_real_and_networked(capsys):
    parser = _build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["collab", "--help"])
    assert exc.value.code == 0
    top_help = capsys.readouterr().out
    for name in ("status", "doctor", "accept", "telegram-send", "init-env", "roles"):
        assert name in top_help

    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["collab", "telegram-send", "--help"])
    assert exc.value.code == 0
    send_help = capsys.readouterr().out
    assert "真实发送" in send_help
    assert "联网" in send_help
    assert "--probe" in send_help
    assert "Telegram" in send_help

    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["collab", "accept", "--help"])
    assert exc.value.code == 0
    accept_help = capsys.readouterr().out
    assert "--bridge-dir" in accept_help
    assert "临时目录" in accept_help

    # 没有易误触的 send / bridge-send 简写：唯一真实发送入口叫 telegram-send。
    for wrong in ("send", "bridge-send"):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(["collab", wrong, "hello"])
        assert exc.value.code == 2
        capsys.readouterr()


def test_register_never_executes_service_or_bridge(monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise AssertionError("register/--help 不应调用 service 或运行 bridge 脚本")

    monkeypatch.setattr(collab_service, "run_bridge_command", boom)
    monkeypatch.setattr(collab_service, "bridge_status", boom)
    monkeypatch.setattr(collab_service, "role_catalog", boom)
    parser = _build_parser()
    for argv in (["collab", "--help"], ["collab", "init-env", "--help"]):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(argv)
        assert exc.value.code == 0
        capsys.readouterr()


def test_bridge_dir_missing_value_is_usage_error(capsys):
    parser = _build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["collab", "doctor", "--bridge-dir"])
    assert exc.value.code == 2
    assert "--bridge-dir" in capsys.readouterr().err
