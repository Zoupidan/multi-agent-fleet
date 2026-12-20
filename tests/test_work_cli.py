"""Offline tests for fleet.work.commands (parser/help/exit codes/fake client)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from fleet import config
from fleet.work import commands
from fleet.work.transport import ProtocolError


class FakeClient:
    def __init__(self, **handlers):
        self.handlers = handlers
        self.calls: list[tuple[str, tuple, dict]] = []
        self.connected = False
        self.closed = False
        self.connect_error: BaseException | None = None

    async def connect(self):
        self.connected = True
        if self.connect_error is not None:
            raise self.connect_error
        return self

    async def close(self):
        self.closed = True

    async def _do(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        value = self.handlers.get(name)
        if callable(value):
            value = value(*args, **kwargs)
            if asyncio.iscoroutine(value):
                value = await value
        if isinstance(value, BaseException):
            raise value
        return value

    async def identity(self):
        return await self._do("identity")

    async def pending_approvals(self):
        return await self._do("pending_approvals")

    async def list_dir(self, path):
        return await self._do("list_dir", path)

    async def read_bytes(self, path):
        return await self._do("read_bytes", path)

    async def write_bytes(self, path, data, **kwargs):
        return await self._do("write_bytes", path, data, **kwargs)

    async def say(self, text, timeout=300.0):
        return await self._do("say", text, timeout=timeout)

    async def image(self, prompt):
        return await self._do("image", prompt)

    async def edit_image(self, path, instruction):
        return await self._do("edit_image", path, instruction)

    async def video(self, prompt):
        return await self._do("video", prompt)

    async def upload(self, local, vm_path):
        return await self._do("upload", local, vm_path)

    async def download(self, vm_path, local):
        return await self._do("download", vm_path, local)

    async def stats(self):
        return await self._do("stats")


def make_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m fleet")
    sub = ap.add_subparsers(dest="domain")
    wp = sub.add_parser("work")
    commands.register(wp)
    return ap


def parse(argv: list[str]) -> argparse.Namespace:
    return make_parser().parse_args(argv)


def install(monkeypatch, fake: FakeClient) -> None:
    monkeypatch.setattr(commands, "make_client", lambda args: fake)


# ---------------------------------------------------------------- help / status


def test_help_lists_all_work_commands(capsys):
    ap = make_parser()
    with pytest.raises(SystemExit) as excinfo:
        ap.parse_args(["work", "--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for name in (
        "status",
        "identity",
        "approvals",
        "fs-list",
        "fs-read",
        "fs-write",
        "say",
        "image",
        "edit",
        "video",
        "upload",
        "download",
        "stats",
    ):
        assert name in out
    with pytest.raises(SystemExit) as excinfo:
        ap.parse_args(["work", "fs-read", "--help"])
    assert excinfo.value.code == 0
    assert "--out" in capsys.readouterr().out


def test_status_is_local_json_and_never_leaks_cookie(tmp_path, monkeypatch, capsys):
    secret = "COOKIE-VALUE-MUST-NOT-APPEAR-123"
    cookie = config.cookie_path("main", tmp_path)
    cookie.parent.mkdir(parents=True, exist_ok=True)
    cookie.write_text(
        json.dumps({"cookies": [{"name": "hatch_sess", "value": secret}, {"name": "x", "value": "y"}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("FLEET_STATE_DIR", str(tmp_path))

    def no_client(args):
        raise AssertionError("status 不应联网/构造 WorkClient")

    monkeypatch.setattr(commands, "make_client", no_client)

    ns = parse(["work", "status", "--account", "main", "--json"])
    assert ns.handler(ns) == 0
    captured = capsys.readouterr()
    info = json.loads(captured.out)
    assert info["account"] == "main"
    assert info["cookie_exists"] is True
    assert info["cookie_count"] == 2
    assert info["has_hatch_sess"] is True
    assert info["gateway_cache_exists"] is False
    assert info["gateway_cache_valid"] is False
    assert secret not in captured.out + captured.err
    assert str(tmp_path) in info["cookie_file"]

    ns2 = parse(["work", "status", "--account", "alt"])
    assert ns2.handler(ns2) == 0
    captured2 = capsys.readouterr()
    assert "account: alt" in captured2.out
    assert "不存在" in captured2.out
    assert secret not in captured2.out + captured2.err


def test_make_client_passes_account_to_work_client(monkeypatch):
    seen = {}
    fake = FakeClient(identity={"name": "Muse"})

    def fake_work_client(account="main", **kwargs):
        seen["account"] = account
        seen["kwargs"] = kwargs
        return fake

    monkeypatch.setattr(commands, "WorkClient", fake_work_client)
    ns = parse(["work", "identity", "--account", "alt"])
    assert ns.handler(ns) == 0
    assert seen["account"] == "alt"
    assert fake.closed is True


# ---------------------------------------------------------------- handlers with fake client


def test_identity_prints_json_and_closes(monkeypatch, capsys):
    fake = FakeClient(identity={"name": "Muse", "path": "IDENTITY.md"})
    install(monkeypatch, fake)
    ns = parse(["work", "identity", "--account", "main"])
    assert ns.handler(ns) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"name": "Muse", "path": "IDENTITY.md"}
    assert fake.connected and fake.closed
    assert fake.calls == [("identity", (), {})]


def test_network_error_goes_to_stderr_nonzero_and_closes(monkeypatch, capsys):
    fake = FakeClient(identity=ProtocolError("network down"))
    install(monkeypatch, fake)
    ns = parse(["work", "identity"])
    rc = ns.handler(ns)
    assert rc == 1
    captured = capsys.readouterr()
    assert "ProtocolError" in captured.err and "network down" in captured.err
    assert "Traceback" not in captured.err
    assert fake.connected and fake.closed


def test_connect_error_returns_nonzero_and_closes(monkeypatch, capsys):
    fake = FakeClient()
    fake.connect_error = ConnectionError("cannot connect")
    install(monkeypatch, fake)
    ns = parse(["work", "stats"])
    assert ns.handler(ns) == 1
    captured = capsys.readouterr()
    assert "ConnectionError" in captured.err
    assert fake.closed is True


def test_approvals_output(monkeypatch, capsys):
    fake = FakeClient(pending_approvals=[{"approval_id": "a1", "display_name": "测试"}])
    install(monkeypatch, fake)
    ns = parse(["work", "approvals"])
    assert ns.handler(ns) == 0
    out = capsys.readouterr().out
    assert "pending=1" in out
    assert "a1" in out and "测试" in out
    assert fake.closed


def test_fs_list_output(monkeypatch, capsys):
    fake = FakeClient(list_dir=[{"name": "AGENTS.md", "type": "file", "size": 10}, {"name": "memory", "type": "directory"}])
    install(monkeypatch, fake)
    ns = parse(["work", "fs-list", "."])
    assert ns.handler(ns) == 0
    out = capsys.readouterr().out
    assert "AGENTS.md" in out and "file" in out and "memory" in out and "directory" in out
    assert fake.calls[0] == ("list_dir", (".",), {})


def test_fs_read_small_truncated_and_out(tmp_path, monkeypatch, capsys):
    fake = FakeClient(read_bytes=b"hello file")
    install(monkeypatch, fake)
    ns = parse(["work", "fs-read", "a.txt"])
    assert ns.handler(ns) == 0
    assert capsys.readouterr().out == "hello file\n"
    assert fake.calls[0] == ("read_bytes", ("a.txt",), {})

    big = b"X" * 10000
    fake2 = FakeClient(read_bytes=big)
    install(monkeypatch, fake2)
    ns = parse(["work", "fs-read", "big.txt", "--max-chars", "50"])
    assert ns.handler(ns) == 0
    captured = capsys.readouterr()
    assert captured.out == "X" * 50 + "\n"
    assert "truncated" in captured.err and "--out" in captured.err

    binary = b"\x00\x01binary-content"
    fake3 = FakeClient(read_bytes=binary)
    install(monkeypatch, fake3)
    out_file = tmp_path / "sub" / "out.bin"
    ns = parse(["work", "fs-read", "a.bin", "--out", str(out_file)])
    assert ns.handler(ns) == 0
    assert out_file.read_bytes() == binary
    assert not list(out_file.parent.glob(f".{out_file.name}.*.part"))
    captured = capsys.readouterr()
    assert "saved" in captured.out and "binary-content" not in captured.out
    assert fake3.closed


def test_fs_write_passes_bytes_and_append_flag(tmp_path, monkeypatch, capsys):
    local = tmp_path / "local.bin"
    local.write_bytes(b"payload")
    fake = FakeClient(write_bytes={"ok": True, "bytes_written": 7, "chunks": 1})
    install(monkeypatch, fake)
    ns = parse(["work", "fs-write", "vm/a.txt", "--file", str(local), "--append"])
    assert ns.handler(ns) == 0
    assert fake.calls[0] == ("write_bytes", ("vm/a.txt", b"payload"), {"append": True})
    assert "wrote 7 bytes -> vm/a.txt" in capsys.readouterr().out
    assert fake.closed

    fake2 = FakeClient(write_bytes={"ok": True, "bytes_written": 7, "chunks": 1})
    install(monkeypatch, fake2)
    ns = parse(["work", "fs-write", "vm/b.txt", "--file", str(local)])
    assert ns.handler(ns) == 0
    assert fake2.calls[0] == ("write_bytes", ("vm/b.txt", b"payload"), {"append": False})

    # 本地文件不存在 → 非零 + stderr，不调用网络
    fake3 = FakeClient()
    install(monkeypatch, fake3)
    ns = parse(["work", "fs-write", "vm/c.txt", "--file", str(tmp_path / "missing.bin")])
    assert ns.handler(ns) == 1
    captured = capsys.readouterr()
    assert "FileNotFoundError" in captured.err
    assert fake3.calls == []
    assert fake3.closed


def test_say_success_and_timeout_exit_codes(monkeypatch, capsys):
    fake = FakeClient(say={"ok": True, "timed_out": False, "text": "hello reply", "media": []})
    install(monkeypatch, fake)
    ns = parse(["work", "say", "hi", "--timeout", "12.5"])
    assert ns.handler(ns) == 0
    assert "hello reply" in capsys.readouterr().out
    assert fake.calls[0] == ("say", ("hi",), {"timeout": 12.5})
    assert fake.closed

    fake2 = FakeClient(
        say={"ok": False, "timed_out": True, "text": "partial reply", "error": "等待 assistant 回复收敛超时"}
    )
    install(monkeypatch, fake2)
    ns = parse(["work", "say", "hi"])
    assert ns.handler(ns) == 1
    captured = capsys.readouterr()
    assert "partial reply" in captured.out
    assert "timed_out=True" in captured.err and "超时" in captured.err
    assert fake2.closed


def test_media_commands_pass_exact_arguments(monkeypatch, capsys):
    fake = FakeClient(
        image={"ok": True, "timed_out": False, "text": "image done"},
        edit_image={"ok": True, "timed_out": False, "text": "edit done"},
        video={"ok": True, "timed_out": False, "text": "video done"},
    )
    install(monkeypatch, fake)

    ns = parse(["work", "image", "a cat"])
    assert ns.handler(ns) == 0 and "image done" in capsys.readouterr().out
    ns = parse(["work", "edit", "vm/a.png", "make it blue"])
    assert ns.handler(ns) == 0 and "edit done" in capsys.readouterr().out
    ns = parse(["work", "video", "a clip"])
    assert ns.handler(ns) == 0 and "video done" in capsys.readouterr().out
    assert fake.calls == [
        ("image", ("a cat",), {}),
        ("edit_image", ("vm/a.png", "make it blue"), {}),
        ("video", ("a clip",), {}),
    ]
    assert fake.closed


def test_upload_download_stats_outputs(monkeypatch, capsys):
    fake = FakeClient(
        upload={"ok": True, "bytes_written": 7, "chunks": 1},
        download={"bytes_written": 3, "local_path": "out.bin"},
        stats={"items": 2, "max_seq": 3, "messages": {"user": 1}},
    )
    install(monkeypatch, fake)

    ns = parse(["work", "upload", "local.bin", "vm/x.bin"])
    assert ns.handler(ns) == 0
    assert "uploaded 7 bytes -> vm/x.bin" in capsys.readouterr().out
    assert fake.calls[-1] == ("upload", ("local.bin", "vm/x.bin"), {})

    ns = parse(["work", "download", "vm/x.bin", "local.bin"])
    assert ns.handler(ns) == 0
    assert "saved local.bin (3 bytes)" in capsys.readouterr().out
    assert fake.calls[-1] == ("download", ("vm/x.bin", "local.bin"), {})

    ns = parse(["work", "stats"])
    assert ns.handler(ns) == 0
    assert json.loads(capsys.readouterr().out)["items"] == 2
    assert fake.calls[-1] == ("stats", (), {})
    assert fake.closed


def test_fs_read_out_is_atomic_and_keeps_old_file_on_replace_failure(tmp_path, monkeypatch, capsys):
    target = tmp_path / "out.bin"
    target.write_bytes(b"old-content")
    fake = FakeClient(read_bytes=b"new-content")
    install(monkeypatch, fake)

    def failing_replace(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(commands.os, "replace", failing_replace)
    ns = parse(["work", "fs-read", "a.bin", "--out", str(target)])
    rc = ns.handler(ns)
    assert rc == 1
    captured = capsys.readouterr()
    assert "OSError" in captured.err and "replace failed" in captured.err
    # 旧目标未被截断/覆盖，且同目录临时文件已清理
    assert target.read_bytes() == b"old-content"
    assert list(tmp_path.glob(f".{target.name}.*.part")) == []
    assert fake.closed


def test_commands_import_and_register_without_cryptography_or_proto():
    repo_root = Path(__file__).resolve().parent.parent
    code = textwrap.dedent(
        """
        import argparse
        import builtins
        import os
        import sys
        import tempfile

        _real_import = builtins.__import__

        def _blocked(name, globals=None, locals=None, fromlist=(), level=0):
            root = name.split(".")[0]
            if level == 0 and root in ("cryptography", "proto", "websockets"):
                raise ModuleNotFoundError("blocked " + name)
            return _real_import(name, globals, locals, fromlist, level)

        builtins.__import__ = _blocked
        import fleet.work.commands as commands

        assert "fleet.work.client" not in sys.modules
        assert "fleet.work.transport" not in sys.modules
        assert "cryptography" not in sys.modules
        assert "proto" not in sys.modules

        ap = argparse.ArgumentParser(prog="python -m fleet")
        sub = ap.add_subparsers(dest="domain")
        wp = sub.add_parser("work")
        commands.register(wp)

        with tempfile.TemporaryDirectory() as tmp:
            os.environ["FLEET_STATE_DIR"] = tmp
            ns = ap.parse_args(["work", "status", "--json"])
            assert ns.handler(ns) == 0

        # status 只需要 transport.describe_local_state，仍不需要 client/crypto/proto
        assert "fleet.work.transport" in sys.modules
        assert "fleet.work.client" not in sys.modules
        assert "cryptography" not in sys.modules
        assert "proto" not in sys.modules
        print("LAZY_OK")
        """
    )
    env = os.environ.copy()
    env.pop("FLEET_STATE_DIR", None)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert "LAZY_OK" in proc.stdout
