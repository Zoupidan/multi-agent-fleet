"""Offline tests for fleet.work.client with a fake gateway (no network)."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import pytest

from fleet.work import (
    FS_WRITE_CHUNK_SIZE,
    RemoteNotFound,
    WorkClient,
    WriteError,
    expand_media,
    item_text,
    parse_session_items,
)
from fleet.work.transport import GatewayError, ProtocolError, RpcTimeout


# ---------------------------------------------------------------- helpers


def ok(obj, status: int = 200) -> dict:
    return {"status": status, "headers": [], "body": json.dumps(obj, ensure_ascii=False).encode("utf-8")}


def raw(body: bytes, status: int = 200) -> dict:
    return {"status": status, "headers": [], "body": body}


class FakeGateway:
    def __init__(self, responder):
        self.responder = responder
        self.calls: list[dict] = []
        self.connect_count = 0
        self.close_count = 0

    async def connect(self):
        self.connect_count += 1
        return self

    async def close(self):
        self.close_count += 1

    async def request(self, service, verb, path, headers=None, body=b"", timeout=60.0):
        payload = None
        if body:
            try:
                payload = json.loads(body.decode("utf-8"))
            except Exception:  # noqa: BLE001
                payload = None
        call = {
            "service": service,
            "verb": verb,
            "path": path,
            "payload": payload,
            "body": body,
            "timeout": timeout,
        }
        self.calls.append(call)
        result = self.responder(call)
        if asyncio.iscoroutine(result):
            result = await result
        if isinstance(result, BaseException):
            raise result
        return result


async def _noop_sleep(seconds: float) -> None:
    return None


def make_client(gw, **kwargs) -> WorkClient:
    kwargs.setdefault("sleep", _noop_sleep)
    kwargs.setdefault("poll_interval", 0.0)
    return WorkClient(gateway=gw, **kwargs)


def run(coro):
    return asyncio.run(coro)


def session_bytes(entries: list[dict]) -> bytes:
    lines = [json.dumps({"type": "session_header", "id": "s"}, ensure_ascii=False)]
    lines += [json.dumps(e, ensure_ascii=False) for e in entries]
    return ("\n".join(lines) + "\n").encode("utf-8")


# ---------------------------------------------------------------- FS read


def test_read_bytes_paginates_full_file_and_validates_each_page():
    size = 2 * 1024 * 1024 + 12345  # 超过一页，确保不会静默截断在 1MiB/2MiB
    content = (bytes(range(256)) * ((size // 256) + 1))[:size]
    offsets: list[int] = []

    def responder(call):
        assert call["path"] == "/fs/read"
        payload = call["payload"]
        off = payload["offset"]
        offsets.append(off)
        page = content[off:off + payload["len"]]
        return ok(
            {
                "ok": True,
                "result": {
                    "path": "/big.bin",
                    "offset": off,
                    "len": len(page),
                    "eof": off + len(page) >= len(content),
                    "data_base64": base64.b64encode(page).decode("ascii"),
                    "text": page[:8].decode("latin1"),
                },
            }
        )

    gw = FakeGateway(responder)
    client = make_client(gw)
    data = run(client.read_bytes("big.bin"))
    assert data == content
    assert len(data) == size
    assert offsets == [0, 2 * 1024 * 1024]
    assert gw.calls[0]["payload"]["len"] >= 2 * 1024 * 1024


def test_read_bytes_follows_server_capped_pages_and_read_text():
    content = "你好，分页测试".encode("utf-8")
    offsets: list[int] = []

    def responder(call):
        payload = call["payload"]
        off = payload["offset"]
        offsets.append(off)
        page = content[off:off + min(payload["len"], 4)]
        return ok(
            {
                "ok": True,
                "result": {
                    "offset": off,
                    "len": len(page),
                    "eof": off + len(page) >= len(content),
                    "data_base64": base64.b64encode(page).decode("ascii"),
                },
            }
        )

    client = make_client(FakeGateway(responder))
    text = run(client.read_text("greeting.txt"))
    assert text == "你好，分页测试"
    assert offsets == [0, 4, 8, 12, 16, 20]


def test_read_bytes_empty_file_is_valid():
    calls = []

    def responder(call):
        calls.append(call)
        return ok({"ok": True, "result": {"offset": 0, "len": 0, "eof": True, "data_base64": ""}})

    client = make_client(FakeGateway(responder))
    assert run(client.read_bytes("empty.bin")) == b""
    assert len(calls) == 1


@pytest.mark.parametrize(
    "response, match",
    [
        (raw(b'{"ok":false,"error":"nope"}', status=404), "HTTP 404"),
        (ok({"ok": True, "result": {}}), "eof|len|空数据"),
        (ok({"ok": True}), "result"),
        (raw(b"not json"), "合法 JSON"),
        (
            ok({"ok": True, "result": {"offset": 0, "len": 0, "eof": False, "data_base64": ""}}),
            "空数据",
        ),
        (
            ok({"ok": True, "result": {"offset": 0, "len": 3, "eof": True, "data_base64": base64.b64encode(b"abcd").decode()}}),
            "len",
        ),
        (
            ok({"ok": True, "result": {"offset": 7, "len": 2, "eof": True, "data_base64": base64.b64encode(b"ab").decode()}}),
            "offset",
        ),
        (
            ok({"ok": True, "result": {"offset": 0, "len": 1, "eof": True, "data_base64": "!!!"}}),
            "解码失败",
        ),
        # eof 存在也不能跳过 offset / len 的必填校验
        (
            ok(
                {
                    "ok": True,
                    "result": {
                        "eof": True,
                        "len": 2,
                        "data_base64": base64.b64encode(b"ab").decode(),
                    },
                }
            ),
            "offset",
        ),
        (
            ok(
                {
                    "ok": True,
                    "result": {
                        "eof": True,
                        "offset": 0,
                        "data_base64": base64.b64encode(b"ab").decode(),
                    },
                }
            ),
            "len",
        ),
        (
            ok(
                {
                    "ok": True,
                    "result": {
                        "eof": True,
                        "data_base64": base64.b64encode(b"ab").decode(),
                    },
                }
            ),
            "len",
        ),
    ],
)
def test_read_bytes_rejects_bad_responses(response, match):
    client = make_client(FakeGateway(lambda call: response))
    with pytest.raises(ProtocolError, match=match):
        run(client.read_bytes("bad.txt"))


def test_read_bytes_raises_rpc_timeout_when_gateway_times_out():
    def responder(call):
        return {"status": None, "headers": [], "body": b"", "timeout": True}

    client = make_client(FakeGateway(responder))
    with pytest.raises(RpcTimeout):
        run(client.read_bytes("slow.txt"))


# ---------------------------------------------------------------- FS stat/list/exists/identity/approvals


def test_stat_list_exists_identity_and_approvals_shapes():
    def responder(call):
        path = call["path"]
        if path == "/fs/stat":
            target = call["payload"]["path"]
            if target == "missing":
                return raw(b'{"ok":false,"error":"not found"}', status=404)
            if target == "broken":
                return raw(b"boom", status=500)
            if target == "top":
                return raw(b'{"path":"/top","size":5}')
            if target == "null":
                return ok({"ok": True, "result": None})
            if target == "json-not-found":
                return ok({"ok": False, "error": {"code": "not_found", "message": "gone"}})
            return ok({"ok": True, "result": {"path": "/wrapped", "size": 3, "modified_ms": 123}})
        if path == "/fs/list":
            target = call["payload"]["path"]
            if target == "wrapped":
                return ok({"ok": True, "result": {"entries": [{"name": "w"}]}})
            if target == "bad":
                return ok({"ok": True, "path": "", "entries": "nope"})
            return ok({"path": "", "entries": [{"name": "a", "type": "file"}, {"name": "b", "type": "directory"}]})
        if path == "/identity":
            return ok({"ok": True, "result": {"name": "Muse", "path": "IDENTITY.md"}})
        if path == "/approvals":
            return ok({"ok": True, "result": {"pending": [{"approval_id": "a1"}], "pending_approvals": [{"approval_id": "a2"}]}})
        raise AssertionError(f"unexpected {call}")

    gw = FakeGateway(responder)
    client = make_client(gw)

    async def main():
        assert await client.stat("x") == {"path": "/wrapped", "size": 3, "modified_ms": 123}
        assert await client.stat("top") == {"path": "/top", "size": 5}
        assert await client.list_dir(".") == [{"name": "a", "type": "file"}, {"name": "b", "type": "directory"}]
        assert await client.list_dir("wrapped") == [{"name": "w"}]
        assert await client.exists("x") is True
        assert await client.exists("missing") is False
        assert await client.exists("json-not-found") is False
        with pytest.raises(ProtocolError) as null_exc:
            await client.exists("null")
        assert not isinstance(null_exc.value, RemoteNotFound)
        with pytest.raises(ProtocolError, match="HTTP 500"):
            await client.exists("broken")
        with pytest.raises(ProtocolError):
            await client.list_dir("bad")
        assert await client.identity() == {"name": "Muse", "path": "IDENTITY.md"}
        # pending 优先；即使 pending=[] 时也会退回 pending_approvals
        assert await client.pending_approvals() == [{"approval_id": "a1"}]

    run(main())


def test_pending_approvals_falls_back_to_pending_approvals_field():
    def responder(call):
        if call["path"] == "/approvals":
            return ok({"ok": True, "result": {"pending": [], "pending_approvals": [{"approval_id": "a2"}]}})
        raise AssertionError(call)

    client = make_client(FakeGateway(responder))
    assert run(client.pending_approvals()) == [{"approval_id": "a2"}]


def test_remote_not_found_only_from_explicit_status_or_json_error_code():
    json_not_found = json.dumps(
        {"ok": False, "error": {"code": "not_found", "message": "missing"}}
    ).encode()
    json_not_found_ok = json.dumps(
        {"ok": True, "error": {"code": "not_found", "message": "missing"}}
    ).encode()
    json_other_code = json.dumps(
        {"ok": False, "error": {"code": "permission_denied", "message": "not found"}}
    ).encode()

    def responder(call):
        target = (call["payload"] or {}).get("path")
        if target == "http404":
            return raw(b'{"ok":false,"error":"not found"}', status=404)
        if target == "http410":
            return raw(b"gone", status=410)
        if target == "json-not-found":
            return raw(json_not_found, status=200)
        if target == "json-not-found-ok":
            return raw(json_not_found_ok, status=200)
        if target == "json-not-found-400":
            return raw(json_not_found, status=400)
        if target == "text-not-found":
            return raw(b"not found", status=500)
        if target == "json-other-code":
            return raw(json_other_code, status=200)
        raise AssertionError(f"unexpected target {target!r}")

    client = make_client(FakeGateway(responder))

    async def main():
        # HTTP 404 / 410
        with pytest.raises(RemoteNotFound) as e404:
            await client.read_bytes("http404")
        exc = e404.value
        assert isinstance(exc, ProtocolError)
        assert exc.status == 404 and exc.path == "http404" and exc.code == "not_found"
        assert "HTTP 404" in str(exc)
        with pytest.raises(RemoteNotFound) as e410:
            await client.read_text("http410")
        assert e410.value.status == 410 and e410.value.path == "http410"
        # JSON error.code == "not_found"（HTTP 200 / 400 都按结构化 code 判定）
        for target, status in (
            ("json-not-found", 200),
            ("json-not-found-ok", 200),
            ("json-not-found-400", 400),
        ):
            with pytest.raises(RemoteNotFound) as ej:
                await client.read_bytes(target)
            assert ej.value.status == status
            assert ej.value.path == target
            assert ej.value.code == "not_found"
            assert isinstance(ej.value, ProtocolError)
        # stat / list_dir 也使用结构化 not-found
        for method in (client.stat, client.list_dir):
            with pytest.raises(RemoteNotFound) as es:
                await method("http404")
            assert es.value.status == 404 and es.value.path == "http404"
            with pytest.raises(RemoteNotFound) as esj:
                await method("json-not-found")
            assert esj.value.status == 200 and esj.value.path == "json-not-found"
            assert esj.value.code == "not_found"
        # 仅文本包含 "not found" 或其它 error.code 不能判成 RemoteNotFound
        with pytest.raises(ProtocolError) as etext:
            await client.read_bytes("text-not-found")
        assert not isinstance(etext.value, RemoteNotFound)
        with pytest.raises(ProtocolError) as eother:
            await client.read_bytes("json-other-code")
        assert not isinstance(eother.value, RemoteNotFound)
        with pytest.raises(ProtocolError) as eother_stat:
            await client.stat("text-not-found")
        assert not isinstance(eother_stat.value, RemoteNotFound)
        # exists 只吞 RemoteNotFound，其它错误继续抛
        assert await client.exists("http404") is False
        assert await client.exists("http410") is False
        assert await client.exists("json-not-found") is False
        with pytest.raises(ProtocolError) as eexists:
            await client.exists("text-not-found")
        assert not isinstance(eexists.value, RemoteNotFound)
        with pytest.raises(ProtocolError) as eexists2:
            await client.exists("json-other-code")
        assert not isinstance(eexists2.value, RemoteNotFound)

    run(main())


# ---------------------------------------------------------------- FS write


def decode_write_part(call: dict) -> bytes:
    return base64.b64decode(call["payload"]["data_base64"])


def test_default_write_chunk_size_is_safe_for_server_body_limit():
    # 真机实测 1_572_864 原始字节（base64 ≈ 2 MiB + JSON/protobuf）首块即 HTTP 413。
    # 默认块大小必须 <= 1 MiB，并给约 2 MiB 的请求体上限留足余量。
    assert FS_WRITE_CHUNK_SIZE == 512 * 1024
    assert FS_WRITE_CHUNK_SIZE <= 1024 * 1024
    base64_len = ((FS_WRITE_CHUNK_SIZE + 2) // 3) * 4
    assert base64_len < 1024 * 1024  # base64 后约 683 KiB


def test_write_bytes_overwrite_chunking_offsets_and_summary():
    writes: list[dict] = []

    def responder(call):
        assert call["path"] == "/fs/write"
        writes.append(call["payload"])
        part = decode_write_part(call)
        return ok({"ok": True, "result": {"bytes_written": len(part), "path": call["payload"]["path"]}})

    gw = FakeGateway(responder)
    client = make_client(gw)
    data = b"0123456789"
    result = run(client.write_bytes("dir/x.bin", data, chunk_size=4))
    assert [w["offset"] for w in writes] == [0, 4, 8]
    assert [w["overwrite"] for w in writes] == [True, False, False]
    assert [w["append"] for w in writes] == [False, True, True]
    assert all(w["create_parent"] is True and w["path"] == "dir/x.bin" for w in writes)
    assert [base64.b64decode(w["data_base64"]) for w in writes] == [b"0123", b"4567", b"89"]
    assert result["bytes_written"] == 10
    assert result["chunks"] == 3
    assert result["path"] == "dir/x.bin"
    assert result["result"] == {"bytes_written": 2, "path": "dir/x.bin"}
    assert result["response"]["ok"] is True

    writes.clear()
    run(client.write_bytes("x.bin", data, overwrite=False, append=True, chunk_size=4, create_parent=False))
    assert [w["offset"] for w in writes] == [0, 4, 8]
    assert [w["overwrite"] for w in writes] == [False, False, False]
    assert [w["append"] for w in writes] == [True, True, True]
    assert all(w["create_parent"] is False for w in writes)


def test_write_bytes_default_chunks_real_repro_size_1_7mb():
    data = (bytes(range(256)) * 7000)[:1_700_000]
    assert len(data) == 1_700_000
    writes: list[dict] = []
    decoded: list[bytes] = []
    raw_bodies: list[bytes] = []

    def responder(call):
        assert call["path"] == "/fs/write"
        writes.append(call["payload"])
        raw_bodies.append(call["body"])
        part = decode_write_part(call)
        decoded.append(part)
        return ok({"ok": True, "result": {"bytes_written": len(part)}})

    client = make_client(FakeGateway(responder))
    result = run(client.write_bytes("workspace/fleet-selftest/write-roundtrip.bin", data))
    chunk = FS_WRITE_CHUNK_SIZE
    assert len(writes) == 4
    assert [w["offset"] for w in writes] == [0, chunk, 2 * chunk, 3 * chunk]
    assert [w["overwrite"] for w in writes] == [True, False, False, False]
    assert [w["append"] for w in writes] == [False, True, True, True]
    assert [len(part) for part in decoded] == [chunk, chunk, chunk, 1_700_000 - 3 * chunk]
    assert b"".join(decoded) == data
    assert result["bytes_written"] == 1_700_000
    assert result["chunks"] == 4 and result["chunks_written"] == 4
    assert result["mode"] == "overwrite"
    # 单请求原始 JSON body（含 base64 与 protobuf 封装）远低于实测触发 413 的 ~2.1 MiB
    assert max(len(body) for body in raw_bodies) < 800_000
    assert all(len(w["data_base64"]) <= 1_000_000 for w in writes)


def test_write_bytes_empty_still_writes_once():
    writes = []

    def responder(call):
        writes.append(call["payload"])
        return ok({"ok": True, "result": {"bytes_written": 0}})

    client = make_client(FakeGateway(responder))
    result = run(client.write_bytes("empty.bin", b""))
    assert len(writes) == 1
    assert writes[0]["offset"] == 0
    assert writes[0]["overwrite"] is True and writes[0]["append"] is False
    assert writes[0]["data_base64"] == ""
    assert result["bytes_written"] == 0 and result["chunks"] == 1


def test_write_bytes_raises_write_error_on_non_200_and_reports_progress():
    writes = []

    def responder(call):
        writes.append(decode_write_part(call))
        if len(writes) == 2:
            return raw(b"disk full", status=507)
        return ok({"ok": True, "result": {"bytes_written": len(writes[-1])}})

    client = make_client(FakeGateway(responder))
    with pytest.raises(WriteError) as excinfo:
        run(client.write_bytes("x.bin", b"0123456789", chunk_size=4))
    assert writes == [b"0123", b"4567"]  # 第二块失败后不再发第三块
    exc = excinfo.value
    assert isinstance(exc, ProtocolError)
    message = str(exc)
    assert "HTTP 507" in message and "第 2/3 块" in message
    assert "远端可能留下不完整文件" in message
    assert "remote_may_be_partial=True" in message
    assert "x.bin" in message
    assert "已写块=1/3" in message and "已写字节=4/10" in message
    assert "write_bytes(path, old_bytes)" in message  # 覆盖失败的恢复建议
    assert exc.path == "x.bin"
    assert exc.bytes_written == exc.written_bytes == 4
    assert exc.bytes_total == exc.total_bytes == 10
    assert exc.chunks_written == 1
    assert exc.chunks_total == exc.total_chunks == 3
    assert exc.failed_chunk == 2
    assert exc.status == 507
    assert exc.mode == "overwrite"
    assert exc.remote_may_be_partial is True


def test_write_bytes_first_chunk_413_is_explicit_and_not_success():
    writes: list[bytes] = []
    error_body = b"Failed to buffer the request body: length limit exceeded"

    def responder(call):
        writes.append(decode_write_part(call))
        return raw(error_body, status=413)

    client = make_client(FakeGateway(responder))
    with pytest.raises(WriteError) as excinfo:
        run(client.write_bytes("workspace/fleet-selftest/write-roundtrip.bin", b"x" * 1024))
    exc = excinfo.value
    assert len(writes) == 1
    assert exc.status == 413
    assert exc.failed_chunk == 1
    assert exc.bytes_written == 0 and exc.chunks_written == 0
    assert exc.bytes_total == 1024 and exc.chunks_total == 1
    assert exc.mode == "overwrite"
    message = str(exc)
    assert "HTTP 413" in message
    assert "Failed to buffer the request body: length limit exceeded" in message
    assert "已写块=0/1" in message and "已写字节=0/1024" in message
    assert "远端可能留下不完整文件" in message
    assert "失败发生在首块确认前" in message


def test_write_bytes_timeout_and_append_failure_are_write_errors():
    calls = 0

    def timeout_responder(call):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ok({"ok": True, "result": {"bytes_written": 4}})
        return {"status": None, "headers": [], "body": b"", "timeout": True}

    client = make_client(FakeGateway(timeout_responder))
    with pytest.raises(WriteError) as excinfo:
        run(client.write_bytes("slow.bin", b"01234567", chunk_size=4))
    exc = excinfo.value
    assert exc.status is None
    assert exc.chunks_written == 1 and exc.bytes_written == 4
    assert exc.failed_chunk == 2 and exc.chunks_total == 2
    assert isinstance(exc.__cause__, RpcTimeout)
    assert "无 HTTP 状态" in str(exc)
    assert "已写块=1/2" in str(exc) and "已写字节=4/8" in str(exc)
    assert "远端可能留下不完整文件" in str(exc)

    writes: list[dict] = []

    def append_responder(call):
        writes.append(call["payload"])
        if len(writes) == 2:
            return raw(b"disk full", status=507)
        return ok({"ok": True, "result": {"bytes_written": 4}})

    client2 = make_client(FakeGateway(append_responder))
    with pytest.raises(WriteError) as excinfo2:
        run(client2.write_bytes("a.bin", b"0123456789", append=True, chunk_size=4))
    exc2 = excinfo2.value
    assert exc2.mode == "append"
    assert [w["append"] for w in writes] == [True, True]
    assert [w["overwrite"] for w in writes] == [False, False]
    assert [w["offset"] for w in writes] == [0, 4]
    assert exc2.chunks_written == 1 and exc2.bytes_written == 4
    assert exc2.failed_chunk == 2 and exc2.status == 507
    assert "追加模式" in str(exc2) and "远端可能留下不完整文件" in str(exc2)


def test_write_bytes_validates_arguments():
    client = make_client(FakeGateway(lambda call: ok({"ok": True})))
    with pytest.raises(ValueError):
        run(client.write_bytes("x", b"a", chunk_size=0))
    with pytest.raises(TypeError):
        run(client.write_bytes("x", "text"))  # type: ignore[arg-type]


# ---------------------------------------------------------------- 对话


def test_send_and_collect_resolves_latest_agent_and_converges():
    old_agent = "11111111-2222-3333-4444-555555555555"
    new_agent = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    session_path = f"agents/agent-{new_agent}/sessions/{new_agent}.jsonl"
    text = "你好，测试一下动态解析"
    before_entries = [
        {"type": "item", "seq": 1, "item": {"type": "message", "role": "user", "text": "old question"}},
        {"type": "item", "seq": 2, "item": {"type": "message", "role": "assistant", "text": "old answer"}},
    ]
    user_entry = {"type": "item", "seq": 4, "item": {"type": "message", "role": "user", "text": text}}
    media_call = {
        "type": "item",
        "seq": 5,
        "item": {"type": "function_call", "name": "media.image_gen", "arguments": {"prompt": "x"}, "call_id": "c1"},
    }
    media_out = {
        "type": "item",
        "seq": 6,
        "item": {"type": "function_call_output", "call_id": "c1", "success": True, "output": {"path": "/workspace/x.png"}},
    }
    assistant_entry = {
        "type": "item",
        "seq": 7,
        "item": {
            "type": "message_parts",
            "role": "assistant",
            "parts": [{"type": "text", "text": "图片已生成："}, {"type": "text", "text": "/workspace/x.png"}],
        },
    }
    state = {"sent": False, "after_reads": 0}

    def responder(call):
        if call["path"] == "/chat/history":
            return ok(
                {
                    "ok": True,
                    "result": {
                        "chat_events": [
                            {"event_name": "message.assistant", "role": "assistant", "parent_agent_id": old_agent, "seq": 2},
                            {"event_name": "message.assistant", "role": "assistant", "parent_agent_id": new_agent, "seq": 5},
                        ]
                    },
                }
            )
        if call["path"] == "/fs/read":
            assert call["payload"]["path"] == session_path
            if not state["sent"]:
                return ok({"ok": True, "result": {"offset": 0, "len": len(session_bytes(before_entries)), "eof": True, "data_base64": base64.b64encode(session_bytes(before_entries)).decode()}})
            state["after_reads"] += 1
            if state["after_reads"] == 1:
                entries = before_entries + [user_entry]
            else:
                entries = before_entries + [user_entry, media_call, media_out, assistant_entry]
            raw_bytes = session_bytes(entries)
            return ok({"ok": True, "result": {"offset": 0, "len": len(raw_bytes), "eof": True, "data_base64": base64.b64encode(raw_bytes).decode()}})
        if call["path"] == "/chat/stream":
            state["sent"] = True
            return ok({"ok": True, "result": {"message_id": "msg-123", "session_id": "sess-x"}})
        raise AssertionError(f"unexpected call {call}")

    gw = FakeGateway(responder)
    client = make_client(gw, clock=lambda: 0.0, stable_observations=2)
    holder: dict = {}

    async def main():
        async with client:
            holder["result"] = await client.say(text, timeout=10)
        assert gw.connect_count == 1 and gw.close_count == 1

    run(main())
    result = holder["result"]
    assert result["ok"] is True and result["timed_out"] is False
    assert result["text"] == "图片已生成：/workspace/x.png"
    assert result["agent_id"] == new_agent
    assert result["session_path"] == session_path
    assert result["message_id"] == "msg-123"
    assert result["user_seq"] == 4
    assert result["assistant_seqs"] == [7]
    assert result["sent"]["session_id"] == "sess-x"
    assert len(result["media"]) == 1
    assert result["media"][0]["name"] == "media.image_gen"
    assert result["media"][0]["success"] is True
    # 调用顺序：先 history 解析 agent，再读发送前 session，再 POST /chat/stream，再轮询
    paths = [(c["verb"], c["path"]) for c in gw.calls]
    assert paths[0] == ("GET", "/chat/history")
    assert paths[1] == ("POST", "/fs/read")
    assert paths[2] == ("POST", "/chat/stream")
    assert gw.calls[2]["payload"] == {"message": text}
    # 轮询到相同状态两次（after_reads=2,3）才收敛返回
    assert state["after_reads"] == 3
    # 不依赖旧 muse_ops 硬编码的 session 路径
    assert old_agent not in result["session_path"]
    assert all(
        old_agent not in json.dumps({"path": c["path"], "payload": c["payload"]}, ensure_ascii=False)
        for c in gw.calls
    )


def test_send_and_collect_matches_message_id_and_resolves_agent_id_field():
    agent = "12345678-1234-1234-1234-123456789abc"
    session_path = f"agents/agent-{agent}/sessions/{agent}.jsonl"
    assistant = {"type": "item", "seq": 20, "item": {"type": "message", "role": "assistant", "text": "收到"}}
    state = {"sent": False, "after_reads": 0}

    def responder(call):
        if call["path"] == "/chat/history":
            # 只有 agent_id 字段（无 parent_agent_id）也要能解析
            return ok({"ok": True, "result": {"chat_events": [{"event_name": "message.assistant", "role": "assistant", "parent_agent_id": None, "agent_id": agent, "seq": 1}]}})
        if call["path"] == "/fs/read":
            assert call["payload"]["path"] == session_path
            if not state["sent"]:
                entries = []
            else:
                state["after_reads"] += 1
                entries = [
                    {"type": "item", "seq": 10, "message_id": "mid-777", "item": {"type": "message", "role": "user", "text": "完全不同的文本"}},
                ]
                if state["after_reads"] >= 2:
                    entries.append(assistant)
            data = session_bytes(entries)
            return ok({"ok": True, "result": {"offset": 0, "len": len(data), "eof": True, "data_base64": base64.b64encode(data).decode()}})
        if call["path"] == "/chat/stream":
            state["sent"] = True
            return ok({"ok": True, "message_id": "mid-777"})
        raise AssertionError(call)

    client = make_client(FakeGateway(responder), clock=lambda: 0.0)
    result = run(client.send_and_collect("原文", timeout=10))
    assert result["ok"] is True and result["timed_out"] is False
    assert result["text"] == "收到"
    assert result["user_seq"] == 10
    assert result["agent_id"] == agent
    assert result["message_id"] == "mid-777"


def test_send_and_collect_timeout_is_explicit():
    agent = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    session_path = f"agents/agent-{agent}/sessions/{agent}.jsonl"
    state = {"sent": False}
    now = [100.0]

    def clock():
        return now[0]

    async def fake_sleep(seconds: float):
        now[0] += seconds

    def responder(call):
        if call["path"] == "/chat/history":
            return ok({"ok": True, "result": {"chat_events": [{"event_name": "message.assistant", "parent_agent_id": agent, "seq": 1}]}})
        if call["path"] == "/fs/read":
            if not state["sent"]:
                entries = []
            else:
                entries = [
                    {"type": "item", "seq": 1, "item": {"type": "message", "role": "user", "text": "没人回复的消息"}},
                ]
            data = session_bytes(entries)
            return ok({"ok": True, "result": {"offset": 0, "len": len(data), "eof": True, "data_base64": base64.b64encode(data).decode()}})
        if call["path"] == "/chat/stream":
            state["sent"] = True
            return ok({"ok": True, "result": {"message_id": "m1"}})
        raise AssertionError(call)

    client = make_client(FakeGateway(responder), clock=clock, sleep=fake_sleep, poll_interval=0.25, stable_observations=2)
    result = run(client.say("没人回复的消息", timeout=1.0))
    assert result["ok"] is False
    assert result["timed_out"] is True
    assert result["text"] is None
    assert result["user_seq"] == 1
    assert result["assistant_seqs"] == []
    assert result["error"]
    assert 1.0 <= now[0] - 100.0 < 1.5


def test_send_and_collect_timeout_with_partial_unstable_reply_is_not_success():
    agent = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
    state = {"sent": False, "polls": 0}
    now = [0.0]

    def clock():
        return now[0]

    async def fake_sleep(seconds: float):
        now[0] += seconds

    def responder(call):
        if call["path"] == "/chat/history":
            return ok({"ok": True, "result": {"chat_events": [{"event_name": "message.assistant", "parent_agent_id": agent, "seq": 1}]}})
        if call["path"] == "/fs/read":
            if not state["sent"]:
                entries = []
            else:
                state["polls"] += 1
                entries = [
                    {"type": "item", "seq": 1, "item": {"type": "message", "role": "user", "text": "流式回复"}},
                    {"type": "item", "seq": 1 + state["polls"], "item": {"type": "message", "role": "assistant", "text": f"部分 {state['polls']}"}},
                ]
            data = session_bytes(entries)
            return ok({"ok": True, "result": {"offset": 0, "len": len(data), "eof": True, "data_base64": base64.b64encode(data).decode()}})
        if call["path"] == "/chat/stream":
            state["sent"] = True
            return ok({"ok": True, "result": {"message_id": "m2"}})
        raise AssertionError(call)

    client = make_client(FakeGateway(responder), clock=clock, sleep=fake_sleep, poll_interval=0.2, stable_observations=2)
    result = run(client.say("流式回复", timeout=0.5))
    assert result["ok"] is False and result["timed_out"] is True
    assert result["text"] is not None and result["text"].startswith("部分")
    assert state["polls"] >= 2


def _say_fixture(agent: str, text: str, entries_after):
    """构造只依赖 fake gateway 的 say 场景 responder。

    ``entries_after(n)`` 返回发送后第 n 次读取 session 时的 item entries（n>=1）。
    """

    session_path = f"agents/agent-{agent}/sessions/{agent}.jsonl"
    state = {"sent": False, "after_reads": 0}

    def encode(entries):
        data = session_bytes(entries)
        return ok(
            {
                "ok": True,
                "result": {
                    "offset": 0,
                    "len": len(data),
                    "eof": True,
                    "data_base64": base64.b64encode(data).decode(),
                },
            }
        )

    def responder(call):
        if call["path"] == "/chat/history":
            return ok(
                {
                    "ok": True,
                    "result": {
                        "chat_events": [
                            {"event_name": "message.assistant", "parent_agent_id": agent, "seq": 1}
                        ]
                    },
                }
            )
        if call["path"] == "/fs/read":
            assert call["payload"]["path"] == session_path
            if not state["sent"]:
                return encode([])
            state["after_reads"] += 1
            return encode(entries_after(state["after_reads"]))
        if call["path"] == "/chat/stream":
            state["sent"] = True
            return ok({"ok": True, "result": {"message_id": state.get("message_id", "mid-1")}})
        raise AssertionError(call)

    return responder, state, session_path


def _advancing_clock():
    now = [0.0]

    def clock():
        return now[0]

    async def fake_sleep(seconds: float):
        now[0] += seconds

    return clock, fake_sleep, now


def test_say_empty_assistant_text_is_not_success_until_valid_text_arrives():
    agent = "10000000-0000-0000-0000-000000000001"
    text = "空回复测试"

    def entries_after(n):
        entries = [
            {"type": "item", "seq": 10, "item": {"type": "message", "role": "user", "text": text}}
        ]
        if n >= 2:
            entries.append(
                {"type": "item", "seq": 11, "item": {"type": "message", "role": "assistant", "text": ""}}
            )
            entries.append(
                {
                    "type": "item",
                    "seq": 12,
                    "item": {"type": "message_parts", "role": "assistant", "parts": [{"type": "file_ref", "file": "x"}]},
                }
            )
        if n >= 3:
            entries.append(
                {
                    "type": "item",
                    "seq": 13,
                    "item": {
                        "type": "message_parts",
                        "role": "assistant",
                        "parts": [{"type": "text", "text": "最终有效回复"}],
                    },
                }
            )
        return entries

    responder, state, _ = _say_fixture(agent, text, entries_after)
    client = make_client(FakeGateway(responder), clock=lambda: 0.0, stable_observations=2)
    result = run(client.say(text, timeout=10))
    assert result["ok"] is True and result["timed_out"] is False
    assert result["text"] == "最终有效回复"
    assert result["assistant_seqs"] == [11, 12, 13]
    # 空文本阶段（after_reads=2）不能提前成功；有效文本到达后还需连续两次一致。
    assert state["after_reads"] >= 4


def test_say_only_empty_or_whitespace_assistant_times_out_explicitly():
    agent = "10000000-0000-0000-0000-000000000002"
    text = "永远空回复"

    def entries_after(n):
        return [
            {"type": "item", "seq": 20, "item": {"type": "message", "role": "user", "text": text}},
            {"type": "item", "seq": 21, "item": {"type": "message", "role": "assistant", "text": "   "}},
            {"type": "item", "seq": 22, "item": {"type": "message", "role": "assistant", "text": ""}},
        ]

    responder, state, _ = _say_fixture(agent, text, entries_after)
    clock, fake_sleep, now = _advancing_clock()
    client = make_client(
        FakeGateway(responder), clock=clock, sleep=fake_sleep, poll_interval=0.2, stable_observations=2
    )
    result = run(client.say(text, timeout=0.5))
    assert result["ok"] is False and result["timed_out"] is True
    assert result["text"] is None
    assert result["user_seq"] == 20
    assert result["assistant_seqs"] == [21, 22]
    assert result["pending_tool_calls"] == []
    assert now[0] >= 0.5 and state["after_reads"] >= 2


def test_say_waits_for_pending_tool_call_across_long_gap_then_converges():
    agent = "10000000-0000-0000-0000-000000000003"
    text = "工具调用测试"

    def entries_after(n):
        entries = [
            {"type": "item", "seq": 4, "item": {"type": "message", "role": "user", "text": text}},
        ]
        if n >= 1:
            entries.append(
                {"type": "item", "seq": 5, "item": {"type": "message", "role": "assistant", "text": "正在调用工具"}}
            )
            entries.append(
                {
                    "type": "item",
                    "seq": 6,
                    "item": {"type": "function_call", "name": "fs.read", "call_id": "c1", "arguments": {}},
                }
            )
        if n >= 6:
            entries.append(
                {
                    "type": "item",
                    "seq": 7,
                    "item": {"type": "function_call_output", "call_id": "c1", "success": True, "output": "ok"},
                }
            )
            entries.append(
                {"type": "item", "seq": 8, "item": {"type": "message", "role": "assistant", "text": "最终结果42"}}
            )
        return entries

    responder, state, _ = _say_fixture(agent, text, entries_after)
    clock, fake_sleep, now = _advancing_clock()
    client = make_client(
        FakeGateway(responder), clock=clock, sleep=fake_sleep, poll_interval=0.2, stable_observations=2
    )
    result = run(client.say(text, timeout=5.0))
    assert result["ok"] is True and result["timed_out"] is False
    # 工具调用之前的 assistant 文本已作废，只返回最后一个工具活动之后的最终答案
    assert result["text"] == "最终结果42"
    assert result["pending_tool_calls"] == []
    assert result["assistant_seqs"] == [5, 8]
    assert result["has_partial_text"] is True
    # 未闭合调用期间跨过 > 2×poll_interval（0.4s）仍不能提前返回；output 在第 6 次读取才到。
    assert state["after_reads"] == 7
    assert now[0] > 2 * 0.2


def test_say_unclosed_tool_call_times_out_instead_of_fake_success():
    agent = "10000000-0000-0000-0000-000000000004"
    text = "工具永不返回"

    def entries_after(n):
        return [
            {"type": "item", "seq": 4, "item": {"type": "message", "role": "user", "text": text}},
            {"type": "item", "seq": 5, "item": {"type": "message", "role": "assistant", "text": "处理中"}},
            {
                "type": "item",
                "seq": 6,
                "item": {"type": "function_call", "name": "shell", "call_id": "pending-1", "arguments": {}},
            },
        ]

    responder, state, _ = _say_fixture(agent, text, entries_after)
    clock, fake_sleep, _now = _advancing_clock()
    client = make_client(
        FakeGateway(responder), clock=clock, sleep=fake_sleep, poll_interval=0.2, stable_observations=2
    )
    result = run(client.say(text, timeout=0.5))
    assert result["ok"] is False and result["timed_out"] is True
    # 中间文本在 function_call 之后已作废，超时不能把它当成答案返回
    assert result["text"] is None
    assert result["has_partial_text"] is True
    assert result["pending_tool_calls"] == ["pending-1"]
    assert "未闭合工具调用" in result["error"]
    assert state["after_reads"] >= 2


def test_say_final_answer_must_follow_last_tool_activity():
    agent = "10000000-0000-0000-0000-000000000008"
    text = "查工具再回答"

    def entries_after(n):
        entries = [
            {"type": "item", "seq": 4, "item": {"type": "message", "role": "user", "text": text}},
        ]
        if n >= 1:
            entries.append(
                {"type": "item", "seq": 5, "item": {"type": "message", "role": "assistant", "text": "我先调用工具查一下。"}}
            )
        if n >= 2:
            entries.append(
                {
                    "type": "item",
                    "seq": 6,
                    "item": {"type": "function_call", "name": "fs.read", "call_id": "c1", "arguments": {}},
                }
            )
        if n >= 3:
            entries.append(
                {
                    "type": "item",
                    "seq": 7,
                    "item": {"type": "function_call_output", "call_id": "c1", "success": True, "output": "ok"},
                }
            )
        # reviewer 时序：输出后延迟多轮，最终文本第 8 次读取才落盘
        if n >= 8:
            entries.append(
                {"type": "item", "seq": 8, "item": {"type": "message", "role": "assistant", "text": "最终答案：42"}}
            )
        return entries

    responder, state, _ = _say_fixture(agent, text, entries_after)
    clock, fake_sleep, now = _advancing_clock()
    client = make_client(
        FakeGateway(responder), clock=clock, sleep=fake_sleep, poll_interval=0.2, stable_observations=2
    )
    result = run(client.say(text, timeout=5.0))
    assert result["ok"] is True and result["timed_out"] is False
    assert result["text"] == "最终答案：42"
    assert "我先调用工具查一下。" not in result["text"]
    assert result["assistant_seqs"] == [5, 8]
    assert result["has_partial_text"] is True
    # 旧实现会在第 4 次读取（工具输出后无 pending）把中间文本当最终答案提前返回
    assert state["after_reads"] == 9
    assert now[0] > 2 * 0.2


def test_say_tool_output_without_final_text_times_out_without_stale_text():
    agent = "10000000-0000-0000-0000-000000000009"
    text = "只调用工具但不给最终文本"

    def entries_after(n):
        return [
            {"type": "item", "seq": 4, "item": {"type": "message", "role": "user", "text": text}},
            {"type": "item", "seq": 5, "item": {"type": "message", "role": "assistant", "text": "中间文本"}},
            {
                "type": "item",
                "seq": 6,
                "item": {"type": "function_call", "name": "fs.read", "call_id": "c1", "arguments": {}},
            },
            {
                "type": "item",
                "seq": 7,
                "item": {"type": "function_call_output", "call_id": "c1", "success": True, "output": "ok"},
            },
        ]

    responder, state, _ = _say_fixture(agent, text, entries_after)
    clock, fake_sleep, _now = _advancing_clock()
    client = make_client(
        FakeGateway(responder), clock=clock, sleep=fake_sleep, poll_interval=0.2, stable_observations=2
    )
    result = run(client.say(text, timeout=0.5))
    assert result["ok"] is False and result["timed_out"] is True
    assert result["text"] is None
    assert result["has_partial_text"] is True
    assert result["pending_tool_calls"] == []
    assert "中间文本" not in str(result["text"])
    assert state["after_reads"] >= 2


def test_say_final_text_immediately_after_tool_output_succeeds():
    agent = "10000000-0000-0000-0000-000000000010"
    text = "工具后紧跟最终文本"

    def entries_after(n):
        return [
            {"type": "item", "seq": 4, "item": {"type": "message", "role": "user", "text": text}},
            {"type": "item", "seq": 5, "item": {"type": "message", "role": "assistant", "text": "中间说明"}},
            {
                "type": "item",
                "seq": 6,
                "item": {"type": "function_call", "name": "fs.read", "call_id": "c1", "arguments": {}},
            },
            {
                "type": "item",
                "seq": 7,
                "item": {"type": "function_call_output", "call_id": "c1", "success": True, "output": "ok"},
            },
            {"type": "item", "seq": 8, "item": {"type": "message", "role": "assistant", "text": "工具后的最终答案"}},
        ]

    responder, state, _ = _say_fixture(agent, text, entries_after)
    client = make_client(FakeGateway(responder), clock=lambda: 0.0, stable_observations=2)
    result = run(client.say(text, timeout=5.0))
    assert result["ok"] is True and result["timed_out"] is False
    assert result["text"] == "工具后的最终答案"
    assert result["has_partial_text"] is True
    assert state["after_reads"] == 2


def test_say_thinking_and_developer_items_do_not_invalidate_final_candidate():
    agent = "10000000-0000-0000-0000-000000000011"
    text = "非工具项不影响"

    def entries_after(n):
        entries = [
            {"type": "item", "seq": 4, "item": {"type": "message", "role": "user", "text": text}},
            {"type": "item", "seq": 5, "item": {"type": "message", "role": "assistant", "text": "最终回复"}},
        ]
        if n >= 2:
            entries.append({"type": "item", "seq": 6, "item": {"type": "thinking", "text": "内部思考"}})
        if n >= 3:
            entries.append(
                {"type": "item", "seq": 7, "item": {"type": "message", "role": "developer", "text": "开发者说明"}}
            )
        return entries

    responder, state, _ = _say_fixture(agent, text, entries_after)
    client = make_client(FakeGateway(responder), clock=lambda: 0.0, stable_observations=3)
    result = run(client.say(text, timeout=5.0))
    assert result["ok"] is True and result["timed_out"] is False
    assert result["text"] == "最终回复"
    # thinking/developer 到达不重置稳定性：只需 3 次观测即成功
    assert state["after_reads"] == 3


def test_say_message_id_mismatch_never_falls_back_to_text_prefix():
    agent = "10000000-0000-0000-0000-000000000005"
    text = "这是一条很长的消息用于测试前缀回退不会发生"

    def entries_after(n):
        return [
            {
                "type": "item",
                "seq": 10,
                "item": {
                    "type": "message",
                    "role": "user",
                    "text": text,
                    "message_id": "mid-other",
                },
            },
            {"type": "item", "seq": 11, "item": {"type": "message", "role": "assistant", "text": "不应被采用"}},
        ]

    responder, state, _ = _say_fixture(agent, text, entries_after)
    # _say_fixture 默认 chat/stream message_id=mid-1，而 session item 里是 mid-other。
    clock, fake_sleep, _now = _advancing_clock()
    client = make_client(
        FakeGateway(responder), clock=clock, sleep=fake_sleep, poll_interval=0.2, stable_observations=2
    )
    result = run(client.say(text, timeout=0.5))
    assert result["ok"] is False and result["timed_out"] is True
    assert result["user_seq"] is None
    assert result["text"] is None
    assert state["after_reads"] >= 1


def test_say_user_text_requires_full_normalized_equality_not_prefix():
    agent = "10000000-0000-0000-0000-000000000006"
    text = "hello world"

    def entries_prefix(n):
        return [
            {
                "type": "item",
                "seq": 10,
                "item": {"type": "message", "role": "user", "text": "hello world extra"},
            },
            {"type": "item", "seq": 11, "item": {"type": "message", "role": "assistant", "text": "不应命中"}},
        ]

    responder1, _state1, _ = _say_fixture(agent, text, entries_prefix)
    clock1, sleep1, _ = _advancing_clock()
    client1 = make_client(
        FakeGateway(responder1), clock=clock1, sleep=sleep1, poll_interval=0.2, stable_observations=2
    )
    # 会话使用 message_id 字段（这里缺字段则退回全文比较）；把 chat_send 的 message_id 设为 None 场景
    # 直接覆盖 responder 的 POST /chat/stream 返回无 message_id。
    orig1 = client1._gateway.responder

    def responder1_no_id(call):
        if call["path"] == "/chat/stream":
            orig_result = orig1(call)
            return ok({"ok": True, "result": {"session_id": "s"}})
        return orig1(call)

    client1._gateway.responder = responder1_no_id
    result1 = run(client1.say(text, timeout=0.5))
    assert result1["ok"] is False and result1["timed_out"] is True
    assert result1["user_seq"] is None

    # 全文规范化相等（CRLF/首尾空白差异）时可以命中
    text2 = "第一行\r\n第二行 "

    def entries_exact(n):
        return [
            {"type": "item", "seq": 30, "item": {"type": "message", "role": "user", "text": "第一行\n第二行"}},
            {"type": "item", "seq": 31, "item": {"type": "message", "role": "assistant", "text": "归一化命中"}},
        ]

    responder2, _state2, _ = _say_fixture(agent, text2, entries_exact)
    orig2 = responder2

    def responder2_no_id(call):
        if call["path"] == "/chat/stream":
            orig2(call)
            return ok({"ok": True, "result": {"session_id": "s"}})
        return orig2(call)

    client2 = make_client(FakeGateway(responder2_no_id), clock=lambda: 0.0, stable_observations=2)
    result2 = run(client2.say(text2, timeout=5.0))
    assert result2["ok"] is True and result2["timed_out"] is False
    assert result2["text"] == "归一化命中"
    assert result2["user_seq"] == 30


def test_say_stops_at_next_user_item_and_picks_latest_identical_user():
    agent = "10000000-0000-0000-0000-000000000007"
    text = "我的问题"

    def entries_boundary(n):
        return [
            {"type": "item", "seq": 4, "item": {"type": "message", "role": "user", "text": text}},
            {"type": "item", "seq": 5, "item": {"type": "message", "role": "assistant", "text": "第一回合回复"}},
            {"type": "item", "seq": 6, "item": {"type": "message", "role": "user", "text": "下一个独立问题"}},
            {"type": "item", "seq": 7, "item": {"type": "message", "role": "assistant", "text": "第二回合回复"}},
        ]

    responder, state, _ = _say_fixture(agent, text, entries_boundary)
    client = make_client(FakeGateway(responder), clock=lambda: 0.0, stable_observations=2)
    result = run(client.say(text, timeout=5.0))
    assert result["ok"] is True and result["timed_out"] is False
    assert result["text"] == "第一回合回复"
    assert "第二回合" not in result["text"]
    assert result["assistant_seqs"] == [5]
    assert result["user_seq"] == 4
    assert state["after_reads"] == 2

    # 多个相同的 user 消息无法区分时选最新一条（seq=6），并只收集它之后的 assistant（seq=7）
    def entries_duplicates(n):
        return [
            {"type": "item", "seq": 4, "item": {"type": "message", "role": "user", "text": "重复消息"}},
            {"type": "item", "seq": 5, "item": {"type": "message", "role": "assistant", "text": "旧回复"}},
            {"type": "item", "seq": 6, "item": {"type": "message", "role": "user", "text": "重复消息"}},
            {"type": "item", "seq": 7, "item": {"type": "message", "role": "assistant", "text": "新回复"}},
        ]

    responder2, _state2, _ = _say_fixture(agent, "重复消息", entries_duplicates)
    client2 = make_client(FakeGateway(responder2), clock=lambda: 0.0, stable_observations=2)
    result2 = run(client2.say("重复消息", timeout=5.0))
    assert result2["ok"] is True and result2["timed_out"] is False
    assert result2["user_seq"] == 6
    assert result2["text"] == "新回复"
    assert result2["assistant_seqs"] == [7]


def test_resolve_main_agent_failure_is_actionable_and_no_hardcoded_fallback():
    calls = []

    def responder(call):
        calls.append(call)
        return ok({"ok": True, "result": {"chat_events": [{"event_name": "message.user", "role": "user", "seq": 1}]}})

    client = make_client(FakeGateway(responder))
    with pytest.raises(ProtocolError) as excinfo:
        run(client.resolve_main_agent())
    message = str(excinfo.value)
    assert "/chat/history" in message
    assert "不会回退" in message
    assert "860907e9" not in message
    assert len(calls) == 1 and calls[0]["path"] == "/chat/history"

    def invalid_id(call):
        calls.append(call)
        return ok({"ok": True, "result": {"chat_events": [{"event_name": "message.assistant", "parent_agent_id": "../evil", "agent_id": None, "seq": 2}]}})

    client2 = make_client(FakeGateway(invalid_id))
    with pytest.raises(ProtocolError, match="不会回退"):
        run(client2.resolve_main_agent())

    def no_result(call):
        return ok({"ok": True, "result": {}})

    with pytest.raises(ProtocolError, match="/chat/history"):
        run(make_client(FakeGateway(no_result)).resolve_main_agent())


# ---------------------------------------------------------------- media / upload / download / stats


def test_media_methods_build_legacy_equivalent_prompts_and_reuse_say():
    captured: list[tuple[str, float]] = []

    async def fake_say(text: str, timeout: float = 300.0):
        captured.append((text, timeout))
        return {"ok": True, "timed_out": False, "text": "done"}

    client = WorkClient(gateway=FakeGateway(lambda call: ok({})))
    client.say = fake_say  # type: ignore[method-assign]

    async def main():
        assert (await client.image("  一只猫  "))["text"] == "done"
        assert (await client.edit_image("workspace/a.png", "只把背景换成蓝色"))["text"] == "done"
        assert (await client.video("一段 5 秒视频"))["text"] == "done"

    run(main())
    assert captured[0][0] == "用 media.image_gen 生成一张图，不用问我确认：一只猫。生成完只告诉我成功还是失败和文件路径。"
    assert captured[1][0] == (
        "用 media.image_gen 编辑这张图：workspace/a.png 。只改这些：只把背景换成蓝色 。"
        "其余全部保持不变。直接生成，不用问我确认。生成完只告诉我成功还是失败和文件路径。"
    )
    assert captured[2][0] == "用 media.generate_video 生成一段视频，不用问我确认：一段 5 秒视频。生成完只告诉我成功还是失败和文件路径。"
    assert all(t == 300.0 for _, t in captured)
    with pytest.raises(ValueError):
        expand_media("unknown", "x")


def test_parse_session_items_and_item_text_helpers():
    raw_bytes = (
        '{"type":"session_header","id":"s"}\n'
        "\n"
        "not-json\n"
        '{"type":"item","seq":1,"item":{"type":"message","role":"user","text":"hi"}}\n'
        '{"type":"item","seq":2,"item":{"type":"message_parts","role":"assistant","parts":[{"type":"text","text":"a"},{"type":"file_ref","file":"x"},{"type":"text","text":"b"}]}}\n'
    ).encode("utf-8")
    items = parse_session_items(raw_bytes)
    assert [i["seq"] for i in items] == [1, 2]
    assert item_text(items[0]["item"]) == "hi"
    assert item_text(items[1]["item"]) == "ab"


def test_upload_download_and_stats(tmp_path: Path):
    agent = "cccccccc-dddd-eeee-ffff-000000000000"
    session_path = f"agents/agent-{agent}/sessions/{agent}.jsonl"
    session_entries = [
        {"type": "item", "seq": 1, "item": {"type": "message", "role": "user", "text": "q"}},
        {"type": "item", "seq": 2, "item": {"type": "message", "role": "assistant", "text": "a"}},
        {"type": "item", "seq": 3, "item": {"type": "function_call", "name": "media.image_gen", "call_id": "c1"}},
        {"type": "item", "seq": 4, "item": {"type": "function_call_output", "call_id": "c1", "success": True, "output": "ok"}},
        {"type": "item", "seq": 5, "item": {"type": "function_call", "name": "fs.read", "call_id": "c2"}},
    ]
    download_content = b"\x00\x01hello-download"
    write_payloads: list[dict] = []

    def serve_bytes(data: bytes, call: dict) -> dict:
        payload = call["payload"]
        off = payload["offset"]
        page = data[off:off + payload["len"]]
        return ok(
            {
                "ok": True,
                "result": {
                    "offset": off,
                    "len": len(page),
                    "eof": off + len(page) >= len(data),
                    "data_base64": base64.b64encode(page).decode("ascii"),
                },
            }
        )

    def responder(call):
        path = call["path"]
        if path == "/fs/write":
            write_payloads.append(call["payload"])
            part = base64.b64decode(call["payload"]["data_base64"])
            return ok({"ok": True, "result": {"bytes_written": len(part)}})
        if path == "/fs/read":
            target = call["payload"]["path"]
            if target == "vm/down.bin":
                return serve_bytes(download_content, call)
            if target == session_path:
                return serve_bytes(session_bytes(session_entries), call)
            raise AssertionError(target)
        if path == "/chat/history":
            return ok({"ok": True, "result": {"chat_events": [{"event_name": "message.assistant", "parent_agent_id": agent, "seq": 1}]}})
        raise AssertionError(call)

    gw = FakeGateway(responder)
    client = make_client(gw)
    local_src = tmp_path / "src.bin"
    local_src.write_bytes(b"upload-me-123")

    async def main():
        up = await client.upload(str(local_src), "vm/up.bin")
        assert up["bytes_written"] == len(b"upload-me-123")
        assert up["vm_path"] == "vm/up.bin"
        assert up["local_path"] == str(local_src)
        assert write_payloads[0]["path"] == "vm/up.bin"
        assert write_payloads[0]["overwrite"] is True and write_payloads[0]["append"] is False
        assert base64.b64decode(write_payloads[0]["data_base64"]) == b"upload-me-123"

        local_dst = tmp_path / "nested" / "out.bin"
        down = await client.download("vm/down.bin", str(local_dst))
        assert down["bytes_written"] == len(download_content)
        assert local_dst.read_bytes() == download_content

        stats = await client.stats()
        assert stats["items"] == 5
        assert stats["max_seq"] == 5
        assert stats["messages"] == {"user": 1, "assistant": 1}
        assert stats["tool_calls_total"] == 2
        assert stats["media_calls"] == {"media.image_gen": 1}
        assert stats["media_total"] == 1
        assert stats["top_tools"][0][0] == "media.image_gen"
        assert stats["agent_id"] == agent
        assert stats["session_path"] == session_path

    run(main())


def test_upload_uses_safe_default_chunks_and_keeps_local_source_intact(tmp_path: Path):
    data = b"u" * 1_700_000
    local = tmp_path / "big-upload.bin"
    local.write_bytes(data)
    decoded_sizes: list[int] = []
    payloads: list[dict] = []

    def responder(call):
        assert call["path"] == "/fs/write"
        payloads.append(call["payload"])
        part = decode_write_part(call)
        decoded_sizes.append(len(part))
        assert len(call["body"]) < 800_000  # 默认块 base64 后远低于 413 上限
        return ok({"ok": True, "result": {"bytes_written": len(part)}})

    client = make_client(FakeGateway(responder))
    result = run(client.upload(str(local), "vm/big-upload.bin"))
    chunk = FS_WRITE_CHUNK_SIZE
    assert decoded_sizes == [chunk, chunk, chunk, 1_700_000 - 3 * chunk]
    assert [p["offset"] for p in payloads] == [0, chunk, 2 * chunk, 3 * chunk]
    assert [p["overwrite"] for p in payloads] == [True, False, False, False]
    assert [p["append"] for p in payloads] == [False, True, True, True]
    assert result["bytes_written"] == 1_700_000
    assert result["chunks"] == 4
    assert local.read_bytes() == data  # 上传只读本地源文件，绝不截断/改写


def test_not_connected_and_context_manager_closes_on_error():
    gw = FakeGateway(lambda call: ok({}))
    client = WorkClient(account="main")
    with pytest.raises(GatewayError):
        run(client.identity())

    async def main():
        with pytest.raises(RuntimeError, match="boom"):
            async with make_client(gw):
                raise RuntimeError("boom")

    run(main())
    assert gw.connect_count == 1
    assert gw.close_count == 1
