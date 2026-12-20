"""fleet.collab 服务层测试：纯离线、只用 tmp_path 里的假文件，不读真实凭据。"""
from __future__ import annotations

import builtins
import json
import subprocess
import sys
from pathlib import Path

import pytest

from fleet.collab import (
    BRIDGE_COMMANDS,
    REQUIRED_SCRIPTS,
    TIMEOUT_EXIT_CODE,
    bridge_dir,
    bridge_status,
    role_catalog,
    run_bridge_command,
)
from fleet.config import REPO_ROOT

METADATA_KEYS = {
    "root",
    "bridge_dir",
    "bridge_dir_exists",
    "scripts",
    "scripts_complete",
    "missing_scripts",
    "config_env_exists",
    "token_file_count",
    "deploy_dir_exists",
    "cell_dir_exists",
    "tests_dir_exists",
    "tests_file_count",
}

DOC_RELATIVES = [
    "L5-fleet/README.md",
    "L2-channel/telegram-bridge.md",
    "L3-automation/README.md",
    "quickstart/README.md",
]


def _write(path: Path, text: str = "# fake\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_bridge(root: Path, scripts=REQUIRED_SCRIPTS) -> Path:
    bridge = bridge_dir(root)
    bridge.mkdir(parents=True, exist_ok=True)
    for name in scripts:
        _write(bridge / name)
    return bridge


def _assert_metadata_only(status: dict, root: Path) -> None:
    """状态里只可能有路径、文件名、布尔和计数，没有地方藏配置/凭据值。"""
    assert set(status) == METADATA_KEYS
    assert status["root"] == str(Path(root).resolve())
    assert status["bridge_dir"] == str(bridge_dir(root))
    assert isinstance(status["scripts"], dict)
    assert set(status["scripts"]) == set(REQUIRED_SCRIPTS)
    assert all(type(v) is bool for v in status["scripts"].values())
    for key in (
        "bridge_dir_exists",
        "scripts_complete",
        "config_env_exists",
        "deploy_dir_exists",
        "cell_dir_exists",
        "tests_dir_exists",
    ):
        assert type(status[key]) is bool, key
    for key in ("token_file_count", "tests_file_count"):
        assert type(status[key]) is int and status[key] >= 0, key
    assert isinstance(status["missing_scripts"], list)
    assert set(status["missing_scripts"]) <= set(REQUIRED_SCRIPTS)
    json.dumps(status, ensure_ascii=False)  # 可 JSON 序列化


# ---------------------------------------------------------------------------
# bridge_dir / bridge_status
# ---------------------------------------------------------------------------


def test_bridge_dir_default_and_relative_to_root(tmp_path):
    assert bridge_dir() == REPO_ROOT / "L2-channel" / "bridge"
    assert bridge_dir() == bridge_dir(REPO_ROOT)
    assert bridge_dir(tmp_path) == tmp_path / "L2-channel" / "bridge"
    # 只定位，不创建
    assert not bridge_dir(tmp_path).exists()


def test_bridge_status_real_repo_scripts_complete_and_no_secret_values():
    status = bridge_status()
    _assert_metadata_only(status, REPO_ROOT)
    assert status["bridge_dir_exists"] is True
    assert status["scripts_complete"] is True
    assert status["missing_scripts"] == []
    for name in (
        "doctor.py",
        "send.py",
        "acceptance.py",
        "init_env.py",
        "broker.py",
        "poller.py",
        "reply_gate.py",
    ):
        assert status["scripts"][name] is True, name
    assert status["deploy_dir_exists"] is True
    assert status["cell_dir_exists"] is True
    assert status["tests_dir_exists"] is True
    assert status["tests_file_count"] > 0
    # 这两个只允许是布尔/计数，真实值不进入返回值。
    assert isinstance(status["config_env_exists"], bool)
    assert isinstance(status["token_file_count"], int)
    dumped = json.dumps(status, ensure_ascii=False)
    for marker in ("CHAT_ID=", "ALLOW_SENDERS=", "OWNER_ID=", "BOT_USERNAME="):
        assert marker not in dumped


def test_bridge_status_real_repo_does_not_open_any_file(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("bridge_status 不应打开任何文件")

    with monkeypatch.context() as m:
        m.setattr(builtins, "open", forbidden)
        m.setattr(Path, "open", forbidden)
        status = bridge_status()
    assert status["bridge_dir_exists"] is True
    assert status["scripts_complete"] is True


def test_bridge_status_missing_directory(tmp_path):
    status = bridge_status(tmp_path)
    _assert_metadata_only(status, tmp_path)
    assert status["bridge_dir_exists"] is False
    assert status["scripts_complete"] is False
    assert not any(status["scripts"].values())
    assert status["missing_scripts"] == list(REQUIRED_SCRIPTS)
    assert status["config_env_exists"] is False
    assert status["token_file_count"] == 0
    assert status["deploy_dir_exists"] is False
    assert status["cell_dir_exists"] is False
    assert status["tests_dir_exists"] is False
    assert status["tests_file_count"] == 0
    # 纯只读：不应创建 bridge 目录
    assert not bridge_dir(tmp_path).exists()


def test_bridge_status_partial_scripts_are_reported_missing(tmp_path):
    _make_bridge(tmp_path, scripts=("doctor.py", "send.py"))
    status = bridge_status(tmp_path)
    _assert_metadata_only(status, tmp_path)
    assert status["bridge_dir_exists"] is True
    assert status["scripts"]["doctor.py"] is True
    assert status["scripts"]["send.py"] is True
    assert status["scripts"]["acceptance.py"] is False
    assert status["scripts_complete"] is False
    assert "acceptance.py" in status["missing_scripts"]
    assert "poller.py" in status["missing_scripts"]
    assert "doctor.py" not in status["missing_scripts"]


def test_bridge_status_complete_tree_counts_tokens_without_reading_secrets(
    tmp_path, monkeypatch
):
    bridge = _make_bridge(tmp_path)
    env_sentinel = "ENV_SENTINEL_6f2c1d"
    token_sentinel = "TOKEN_SENTINEL_9a8b7c:not-a-real-token"
    token_bak_sentinel = "TOKEN_BAK_SENTINEL_42"
    _write(
        bridge / "config.env",
        f"CHAT_ID=-1001234567890\nALLOW_SENDERS=111\nBOT_USERNAME={env_sentinel}\n",
    )
    _write(bridge / ".token", token_sentinel + "\n")
    _write(bridge / ".token.bak", token_bak_sentinel + "\n")
    # 目录、相似但不匹配的名字都不应计入
    (bridge / ".token.dir").mkdir()
    _write(bridge / ".token.dir" / "inside", "ignored")
    _write(bridge / ".tokens", "not matched")
    (bridge / "deploy").mkdir()
    (bridge / "cell").mkdir()
    tests = bridge / "tests"
    tests.mkdir()
    _write(tests / "test_a.py")
    _write(tests / "test_b.py")
    _write(tests / "__pycache__" / "test_a.cpython-311.pyc", "junk")
    _write(tests / "notes.txt", "junk")

    def forbidden(*args, **kwargs):
        raise AssertionError("bridge_status 不应打开任何文件")

    with monkeypatch.context() as m:
        m.setattr(builtins, "open", forbidden)
        m.setattr(Path, "open", forbidden)
        status = bridge_status(tmp_path)

    _assert_metadata_only(status, tmp_path)
    assert status["bridge_dir_exists"] is True
    assert status["scripts_complete"] is True
    assert status["missing_scripts"] == []
    assert status["config_env_exists"] is True
    assert status["token_file_count"] == 2  # .token 与 .token.bak，不读内容
    assert status["deploy_dir_exists"] is True
    assert status["cell_dir_exists"] is True
    assert status["tests_dir_exists"] is True
    assert status["tests_file_count"] == 3  # tests/ 直接子文件，不含子目录内容

    dumped = json.dumps(status, ensure_ascii=False)
    for sentinel in (
        env_sentinel,
        token_sentinel,
        token_bak_sentinel,
        "CHAT_ID=-1001234567890",
        "ALLOW_SENDERS=111",
    ):
        assert sentinel not in dumped


# ---------------------------------------------------------------------------
# run_bridge_command：白名单、参数/解释器/cwd、capture、超时
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,script", sorted(BRIDGE_COMMANDS.items()))
def test_run_bridge_command_maps_whitelist_with_sys_executable_cwd_and_args(
    name, script, tmp_path, monkeypatch
):
    captured = {}
    fake_python = str(tmp_path / "fake-python.exe")

    def fake_runner(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(sys, "executable", fake_python)
    rc = run_bridge_command(
        name,
        ["--flag", "值 带空格"],
        root=tmp_path,
        timeout=3.5,
        runner=fake_runner,
    )
    bridge = bridge_dir(tmp_path)
    assert rc == 0
    assert captured["cmd"] == [
        fake_python,
        str(bridge / script),
        "--flag",
        "值 带空格",
    ]
    assert captured["kwargs"] == {
        "cwd": str(bridge),
        "capture_output": False,  # 默认继承 stdio
        "timeout": 3.5,
    }
    assert "env" not in captured["kwargs"]  # 继承环境，不读不写环境值


@pytest.mark.parametrize(
    "name",
    ["", "unknown", "doctor.py", "../doctor", "status", "roles", "rm -rf /", "Send"],
)
def test_run_bridge_command_rejects_non_whitelist_names(name):
    called = []

    def fake_runner(*args, **kwargs):
        called.append((args, kwargs))
        return subprocess.CompletedProcess([], 0)

    with pytest.raises(ValueError, match="白名单"):
        run_bridge_command(name, [], runner=fake_runner)
    assert called == []


def test_run_bridge_command_rejects_string_extra_args(tmp_path):
    called = []

    def fake_runner(*args, **kwargs):
        called.append((args, kwargs))
        return 0

    with pytest.raises(TypeError):
        run_bridge_command("doctor", "--verbose", root=tmp_path, runner=fake_runner)
    assert called == []


def test_run_bridge_command_capture_returns_completed_process(tmp_path):
    captured = {}

    def fake_runner(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            cmd, 3, stdout=b"out-bytes", stderr=b"err-bytes"
        )

    result = run_bridge_command(
        "send",
        ["--probe", "x"],
        root=tmp_path,
        timeout=9,
        capture=True,
        runner=fake_runner,
    )
    assert isinstance(result, subprocess.CompletedProcess)
    assert result.returncode == 3
    assert result.stdout == b"out-bytes"
    assert result.stderr == b"err-bytes"
    assert captured["kwargs"]["capture_output"] is True
    assert captured["kwargs"]["timeout"] == 9
    assert captured["cmd"][2:] == ["--probe", "x"]


def test_run_bridge_command_tolerates_int_from_injected_runner(tmp_path):
    def fake_runner(cmd, **kwargs):
        return 7

    rc = run_bridge_command("accept", [], root=tmp_path, runner=fake_runner)
    assert rc == 7
    result = run_bridge_command(
        "accept", [], root=tmp_path, capture=True, runner=fake_runner
    )
    assert isinstance(result, subprocess.CompletedProcess)
    assert result.returncode == 7


def test_run_bridge_command_timeout_non_capture_is_124_and_safe(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("FLEET_COLLAB_FAKE_SECRET", "ENV_SECRET_SHOULD_NOT_APPEAR")

    def timeout_runner(cmd, **kwargs):
        raise subprocess.TimeoutExpired(
            cmd,
            kwargs["timeout"],
            output=b"partial ENV_SECRET_SHOULD_NOT_APPEAR",
        )

    rc = run_bridge_command(
        "send",
        ["SECRET_ARG_SHOULD_NOT_APPEAR"],
        root=tmp_path,
        timeout=0.01,
        runner=timeout_runner,
    )
    captured = capsys.readouterr()
    assert rc == TIMEOUT_EXIT_CODE == 124
    assert "超时" in captured.err
    assert "send" in captured.err
    assert captured.out == ""
    assert "ENV_SECRET_SHOULD_NOT_APPEAR" not in captured.err
    assert "SECRET_ARG_SHOULD_NOT_APPEAR" not in captured.err


def test_run_bridge_command_timeout_capture_returns_completed_process(tmp_path):
    def timeout_runner(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    result = run_bridge_command(
        "accept",
        ["SECRET_ARG_SHOULD_NOT_APPEAR"],
        root=tmp_path,
        timeout=2,
        capture=True,
        runner=timeout_runner,
    )
    assert isinstance(result, subprocess.CompletedProcess)
    assert result.returncode == 124
    assert result.stdout == b""
    text = result.stderr.decode("utf-8")
    assert "超时" in text
    assert "SECRET_ARG_SHOULD_NOT_APPEAR" not in text


def test_run_bridge_command_bridge_dir_override(tmp_path):
    alt = tmp_path / "custom bridge"
    alt.mkdir()
    captured = {}

    def fake_runner(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0)

    rc = run_bridge_command(
        "doctor",
        ["--x"],
        root=tmp_path / "ignored-root",
        runner=fake_runner,
        bridge_dir_override=alt,
    )
    assert rc == 0
    assert captured["cmd"] == [sys.executable, str(alt / "doctor.py"), "--x"]
    assert captured["kwargs"]["cwd"] == str(alt)


def test_run_bridge_command_real_subprocess_capture(tmp_path):
    """真实 subprocess.run 路径：只运行 tmp_path 里的假脚本，不触碰 L2 目录。"""
    bridge = bridge_dir(tmp_path)
    bridge.mkdir(parents=True)
    _write(
        bridge / "acceptance.py",
        "import os, sys\n"
        "print('cwd=' + os.getcwd())\n"
        "print('args=' + repr(sys.argv[1:]))\n"
        "print('err-line', file=sys.stderr)\n"
        "sys.exit(5)\n",
    )
    result = run_bridge_command(
        "accept", ["--verbose", "hello world"], root=tmp_path, timeout=30, capture=True
    )
    assert isinstance(result, subprocess.CompletedProcess)
    assert result.returncode == 5
    out = result.stdout.decode("utf-8", errors="replace")
    err = result.stderr.decode("utf-8", errors="replace")
    assert "args=['--verbose', 'hello world']" in out
    assert "cwd=" + str(bridge) in out
    assert err.strip() == "err-line"


def test_run_bridge_command_real_subprocess_inherits_stdio(tmp_path, capfd):
    bridge = bridge_dir(tmp_path)
    bridge.mkdir(parents=True)
    _write(
        bridge / "doctor.py",
        "import sys\n"
        "print('inherited-out')\n"
        "print('inherited-err', file=sys.stderr)\n"
        "sys.exit(4)\n",
    )
    rc = run_bridge_command("doctor", [], root=tmp_path, timeout=30)
    captured = capfd.readouterr()
    assert rc == 4
    assert "inherited-out" in captured.out
    assert "inherited-err" in captured.err


# ---------------------------------------------------------------------------
# role_catalog
# ---------------------------------------------------------------------------


def test_role_catalog_real_repo_lists_roles_and_existing_docs(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("role_catalog 不应打开/读取文档")

    with monkeypatch.context() as m:
        m.setattr(builtins, "open", forbidden)
        m.setattr(Path, "open", forbidden)
        catalog = role_catalog()

    assert catalog["root"] == str(REPO_ROOT.resolve())
    roles = {r["role"]: r for r in catalog["roles"]}
    assert list(roles) == ["Owner", "Manager", "Member"]
    for role in catalog["roles"]:
        assert role["zh"] and role["stage"] and role["summary"]
    docs = {d["relative"]: d for d in catalog["docs"]}
    assert set(docs) == set(DOC_RELATIVES)
    assert catalog["missing"] == []
    for relative, doc in docs.items():
        path = Path(doc["path"])
        assert path.is_absolute()
        assert path.is_file()
        assert path == REPO_ROOT / relative
        assert doc["title"] and doc["key"]


def test_role_catalog_lists_only_existing_docs_in_tmp_root(tmp_path, monkeypatch):
    doc_body = "DOC_BODY_SENTINEL_9f3e"
    _write(tmp_path / "L5-fleet" / "README.md", doc_body)
    _write(tmp_path / "quickstart" / "README.md", doc_body)

    def forbidden(*args, **kwargs):
        raise AssertionError("role_catalog 不应打开/读取文档")

    with monkeypatch.context() as m:
        m.setattr(builtins, "open", forbidden)
        m.setattr(Path, "open", forbidden)
        catalog = role_catalog(tmp_path)

    assert [d["relative"] for d in catalog["docs"]] == [
        "L5-fleet/README.md",
        "quickstart/README.md",
    ]
    assert catalog["missing"] == [
        "L2-channel/telegram-bridge.md",
        "L3-automation/README.md",
    ]
    for doc in catalog["docs"]:
        assert Path(doc["path"]).is_file()
        assert Path(doc["path"]).is_relative_to(tmp_path.resolve())
    dumped = json.dumps(catalog, ensure_ascii=False)
    assert doc_body not in dumped
    for relative in catalog["missing"]:
        assert relative not in [Path(d["path"]).name for d in catalog["docs"]]


def test_role_catalog_empty_root_has_roles_but_no_docs(tmp_path):
    catalog = role_catalog(tmp_path)
    assert [r["role"] for r in catalog["roles"]] == ["Owner", "Manager", "Member"]
    assert catalog["docs"] == []
    assert catalog["missing"] == DOC_RELATIVES
    # 返回的是静态说明副本，外部修改不污染下一次调用。
    catalog["roles"][0]["summary"] = "mutated"
    assert role_catalog(tmp_path)["roles"][0]["summary"] != "mutated"
