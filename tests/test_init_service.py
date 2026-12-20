from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from fleet import config
from fleet.init import service


def _make_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "onboard" / "tools").mkdir(parents=True)
    (root / "onboard" / "tools" / "login.py").write_text("# stub\n", encoding="utf-8")
    (root / "proto" / "tools").mkdir(parents=True)
    (root / "proto" / "tools" / "muse_proto.py").write_text("# stub\n", encoding="utf-8")
    (root / "L1-memory").mkdir()
    (root / "L2-channel" / "bridge").mkdir(parents=True)
    (root / "fleet").mkdir()
    return root


def _write_cookie(
    state: Path,
    account: str = "main",
    names: tuple[str, ...] = ("hatch_sess", "hatch_gw"),
) -> Path:
    path = config.cookie_path(account, state)
    path.parent.mkdir(parents=True, exist_ok=True)
    cookies = [
        {"name": name, "value": f"SENSITIVE_COOKIE_VALUE_{index}", "domain": ".muse.ai"}
        for index, name in enumerate(names)
    ]
    path.write_text(json.dumps({"cookies": cookies}), encoding="utf-8")
    return path


def test_check_environment_ok_with_injected_root(tmp_path, monkeypatch):
    root = _make_root(tmp_path)
    state = tmp_path / "state_home"
    state.mkdir()
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))

    report = service.check_environment(
        root,
        dependency_probe=lambda name: True,
        platform_name="Windows",
        python_version=(3, 11, 9),
    )

    assert report["ok"] is True
    assert report["status"] == "pass"
    assert report["summary"]["fail"] == 0
    assert report["python"] == {"version": "3.11.9", "required": ">=3.10", "ok": True}
    assert all(report["dependencies"]["required"].values())
    assert report["dependencies"]["optional"] == {"pytest": True}
    assert all(report["paths"].values())
    assert report["state"]["exists"] is True
    assert report["state"]["writable"] is True
    assert report["platform"]["windows_cookie_dump"] is True
    ids = {check["id"] for check in report["checks"]}
    assert {
        "env.python",
        "env.dependency.cryptography",
        "env.dependency.websockets",
        "env.dependency.curl_cffi",
        "env.dependency.pytest",
        "env.path.onboard/tools/login.py",
        "env.path.proto/tools/muse_proto.py",
        "env.path.L1-memory",
        "env.path.L2-channel/bridge",
        "env.path.fleet",
        "env.state_dir",
        "env.platform",
    }.issubset(ids)


def test_check_environment_missing_required_dependency_fails(tmp_path, monkeypatch):
    root = _make_root(tmp_path)
    state = tmp_path / "state_home"
    state.mkdir()
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))

    def probe(name: str):
        if name == "curl_cffi":
            raise ImportError("missing curl_cffi")
        return True

    report = service.check_environment(root, dependency_probe=probe, platform_name="Windows")

    assert report["ok"] is False
    assert report["status"] == "fail"
    dep = next(c for c in report["checks"] if c["id"] == "env.dependency.curl_cffi")
    assert dep["status"] == "fail"
    assert "ImportError" in dep["detail"]


def test_check_environment_missing_pytest_is_warning_only(tmp_path, monkeypatch):
    root = _make_root(tmp_path)
    state = tmp_path / "state_home"
    state.mkdir()
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))

    def probe(name: str):
        if name == "pytest":
            raise ModuleNotFoundError("no pytest")
        return True

    report = service.check_environment(root, dependency_probe=probe, platform_name="Windows")

    assert report["ok"] is True
    assert report["status"] == "warn"
    pytest_check = next(c for c in report["checks"] if c["id"] == "env.dependency.pytest")
    assert pytest_check["status"] == "warn"
    assert report["summary"]["warn"] >= 1


def test_check_environment_missing_path_old_python_and_non_windows_hint(tmp_path, monkeypatch):
    root = _make_root(tmp_path)
    state = tmp_path / "state_home"
    state.mkdir()
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))
    (root / "onboard" / "tools" / "login.py").unlink()

    report = service.check_environment(
        root,
        dependency_probe=lambda name: True,
        platform_name="Linux",
        python_version=(3, 9, 18),
    )

    assert report["ok"] is False
    assert report["python"]["ok"] is False
    login_check = next(
        c for c in report["checks"] if c["id"] == "env.path.onboard/tools/login.py"
    )
    assert login_check["status"] == "fail"
    hint_check = next(c for c in report["checks"] if c["id"] == "env.cookie_dump")
    assert hint_check["status"] == "warn"
    assert "Windows" in hint_check["detail"]


def test_check_environment_missing_state_warns_without_creating(tmp_path, monkeypatch):
    root = _make_root(tmp_path)
    state = tmp_path / "state_not_created"
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))

    report = service.check_environment(
        root,
        dependency_probe=lambda name: True,
        platform_name="Windows",
        python_version=(3, 11, 9),
    )

    assert report["ok"] is True
    assert report["status"] == "warn"
    state_check = next(c for c in report["checks"] if c["id"] == "env.state_dir")
    assert state_check["status"] == "warn"
    assert report["state"]["exists"] is False
    assert state.exists() is False


def test_check_account_missing_cookie_file(tmp_path):
    state = tmp_path / "state"
    state.mkdir()

    report = service.check_account("main", state=state)

    assert report["ok"] is False
    assert report["status"] == "fail"
    assert report["cookie"]["exists"] is False
    assert report["cookie"]["valid_json"] is False
    assert report["gateway"]["exists"] is False
    assert report["gateway"]["valid_json"] is None


def test_check_account_bad_json_is_sanitized(tmp_path):
    state = tmp_path / "state"
    path = config.cookie_path("main", state)
    path.parent.mkdir(parents=True)
    path.write_text('{"cookies": [{"value": "SENSITIVE_BROKEN_SECRET"', encoding="utf-8")

    report = service.check_account("main", state=state)
    serialized = json.dumps(report, ensure_ascii=False)

    assert report["ok"] is False
    assert report["cookie"]["exists"] is True
    assert report["cookie"]["valid_json"] is False
    assert report["cookie"]["cookie_count"] == 0
    assert "SENSITIVE_BROKEN_SECRET" not in serialized
    json_check = next(c for c in report["checks"] if c["id"] == "account.cookie_json")
    assert json_check["status"] == "fail"


def test_check_account_missing_hatch_sess(tmp_path):
    state = tmp_path / "state"
    _write_cookie(state, names=("hatch_gw", "hatch_vml"))

    report = service.check_account("main", state=state)
    serialized = json.dumps(report, ensure_ascii=False)

    assert report["ok"] is False
    assert report["cookie"]["valid_json"] is True
    assert report["cookie"]["cookie_count"] == 2
    assert report["cookie"]["has_hatch_sess"] is False
    assert "SENSITIVE_COOKIE_VALUE" not in serialized
    hatch_check = next(c for c in report["checks"] if c["id"] == "account.hatch_sess")
    assert hatch_check["status"] == "fail"


def test_check_account_valid_synthetic_cookie_redacts_values(tmp_path):
    state = tmp_path / "state"
    _write_cookie(state, names=("hatch_sess", "hatch_gw"))

    report = service.check_account("main", state=state)
    serialized = json.dumps(report, ensure_ascii=False)

    assert report["ok"] is True
    assert report["status"] == "pass"
    assert report["cookie"]["exists"] is True
    assert report["cookie"]["valid_json"] is True
    assert report["cookie"]["cookie_count"] == 2
    assert report["cookie"]["has_hatch_sess"] is True
    assert "SENSITIVE_COOKIE_VALUE" not in serialized
    assert "hatch_sess" in serialized


def test_check_account_gateway_invalid_json_is_warning_not_crash(tmp_path):
    state = tmp_path / "state"
    _write_cookie(state)
    gateway = config.gateway_cache_path("main", state)
    gateway.parent.mkdir(parents=True, exist_ok=True)
    gateway.write_text('{"token": "SENSITIVE_GATEWAY_BROKEN"', encoding="utf-8")

    report = service.check_account("main", state=state)
    serialized = json.dumps(report, ensure_ascii=False)

    assert report["ok"] is True
    assert report["status"] == "warn"
    assert report["gateway"]["exists"] is True
    assert report["gateway"]["valid_json"] is False
    assert "SENSITIVE_GATEWAY_BROKEN" not in serialized
    gateway_check = next(c for c in report["checks"] if c["id"] == "account.gateway_cache")
    assert gateway_check["status"] == "warn"

    gateway.write_text('{"token": "SENSITIVE_GATEWAY_VALID"}', encoding="utf-8")
    report2 = service.check_account("main", state=state)
    assert report2["ok"] is True
    assert report2["gateway"]["valid_json"] is True
    assert "SENSITIVE_GATEWAY_VALID" not in json.dumps(report2, ensure_ascii=False)


def test_check_account_uses_isolated_paths_for_other_account(tmp_path):
    state = tmp_path / "state"
    _write_cookie(state, account="alt")

    report = service.check_account("alt", state=state)

    assert report["ok"] is True
    assert report["account"] == "alt"
    assert Path(report["cookie"]["path"]) == state / "auth" / "alt.cookies.json"
    assert Path(report["gateway"]["path"]) == state / "auth" / "gateway-alt.json"


def test_check_account_rejects_bad_account_name(tmp_path):
    with pytest.raises(ValueError):
        service.check_account("../escape", state=tmp_path)


class _FakeClient:
    instances: list["_FakeClient"] = []

    def __init__(self, account: str = "main"):
        self.account = account
        self.calls: list[str] = []
        self.__class__.instances.append(self)

    async def connect(self):
        self.calls.append("connect")

    async def identity(self):
        self.calls.append("identity")
        return {
            "ok": True,
            "result": {
                "name": "Muse",
                "email": "private@example.com",
                "token": "SENSITIVE_IDENTITY_TOKEN",
                "avatar": {"url": "https://example.invalid/a?access_token=SENSITIVE_QUERY"},
            },
        }

    async def close(self):
        self.calls.append("close")


def test_check_live_success_reports_only_name_and_closes(tmp_path, monkeypatch):
    state = tmp_path / "state"
    _write_cookie(state)
    _FakeClient.instances.clear()
    monkeypatch.setattr(service, "_load_work_client", lambda: _FakeClient)

    result = service.check_live("main", state=state)
    serialized = json.dumps(result, ensure_ascii=False)

    assert result["ok"] is True
    assert result["name"] == "Muse"
    assert result["name_set"] is True
    assert isinstance(result["latency_ms"], (int, float))
    for secret in (
        "SENSITIVE_IDENTITY_TOKEN",
        "SENSITIVE_QUERY",
        "private@example.com",
        "avatar",
    ):
        assert secret not in serialized
    client = _FakeClient.instances[-1]
    assert client.account == "main"
    assert client.calls == ["connect", "identity", "close"]


def test_check_live_name_missing_is_reported_as_unset(tmp_path, monkeypatch):
    state = tmp_path / "state"
    _write_cookie(state)

    class NoNameClient(_FakeClient):
        async def identity(self):
            self.calls.append("identity")
            return {"ok": True, "result": {"avatar": {"private": "SENSITIVE_AVATAR"}}}

    monkeypatch.setattr(service, "_load_work_client", lambda: NoNameClient)

    result = service.check_live("main", state=state)

    assert result["ok"] is True
    assert result["name_set"] is False
    assert "name" not in result
    assert "SENSITIVE_AVATAR" not in json.dumps(result, ensure_ascii=False)


def test_check_live_connect_failure_is_classified_and_sanitized(tmp_path, monkeypatch):
    state = tmp_path / "state"
    _write_cookie(state)
    instances: list["_FakeClient"] = []

    class FailingClient(_FakeClient):
        def __init__(self, account: str = "main"):
            super().__init__(account)
            instances.append(self)

        async def connect(self):
            self.calls.append("connect")
            raise RuntimeError(
                "connect failed https://host.invalid/path?token=SENSITIVE_CONNECT_TOKEN"
            )

    monkeypatch.setattr(service, "_load_work_client", lambda: FailingClient)

    result = service.check_live("main", state=state)
    serialized = json.dumps(result, ensure_ascii=False)

    assert result["ok"] is False
    assert result["error_kind"] == "connect_failed"
    assert "连接失败" in result["error"]
    assert "SENSITIVE_CONNECT_TOKEN" not in serialized
    assert "host.invalid" not in serialized
    assert instances[-1].calls == ["connect", "close"]


def test_check_live_timeout_is_classified_and_closes(tmp_path, monkeypatch):
    state = tmp_path / "state"
    _write_cookie(state)
    instances: list["_FakeClient"] = []

    class SlowClient(_FakeClient):
        def __init__(self, account: str = "main"):
            super().__init__(account)
            instances.append(self)

        async def identity(self):
            self.calls.append("identity")
            await asyncio.sleep(0.2)
            return {"name": "late"}

    monkeypatch.setattr(service, "_load_work_client", lambda: SlowClient)

    result = service.check_live("main", state=state, timeout=0.02)

    assert result["ok"] is False
    assert result["error_kind"] == "timeout"
    assert "超时" in result["error"]
    assert instances[-1].calls == ["connect", "identity", "close"]


def test_check_live_missing_cookie_does_not_load_client(tmp_path, monkeypatch):
    state = tmp_path / "empty_state"
    state.mkdir()

    def _unexpected_load():
        raise AssertionError("missing cookie should short-circuit before loading WorkClient")

    monkeypatch.setattr(service, "_load_work_client", _unexpected_load)

    result = service.check_live("main", state=state)

    assert result["ok"] is False
    assert result["error_kind"] == "missing_cookie"
    assert "cookie" in result["error"]


def test_check_live_cookie_exception_is_missing_cookie(tmp_path, monkeypatch):
    state = tmp_path / "state"
    _write_cookie(state)

    class CookieMissingClient(_FakeClient):
        def __init__(self, account: str = "main"):
            raise FileNotFoundError("cookie missing TOKEN=SENSITIVE_FILE_SECRET")

    monkeypatch.setattr(service, "_load_work_client", lambda: CookieMissingClient)

    result = service.check_live("main", state=state)

    assert result["ok"] is False
    assert result["error_kind"] == "missing_cookie"
    assert "SENSITIVE_FILE_SECRET" not in json.dumps(result, ensure_ascii=False)


def test_format_report_json_and_chinese_table(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    report = service.check_account("main", state=state)

    parsed = json.loads(service.format_report(report, json_mode=True))
    assert parsed == report

    human = service.format_report(report, json_mode=False)
    assert "[FAIL]" in human
    assert "汇总" in human
    assert "未就绪" in human
    assert "main" in human
