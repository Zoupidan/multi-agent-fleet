"""Offline tests for fleet.work.transport (no network, no real state)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time

import pytest

from fleet import config
from fleet.work import transport
from fleet.work.transport import (
    AuthError,
    Gateway,
    GatewayConnectError,
    MuseAuth,
    ProtocolError,
    RpcTimeout,
    describe_local_state,
    jwt_iat,
    pb,
    redact_text,
)


# ---------------------------------------------------------------- helpers


def make_jwt(iat: int) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps({"iat": iat}).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


def write_cookie(state, account: str = "main", value: str = "cookie-secret-value") -> object:
    path = config.cookie_path(account, state)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "hatch_sess", "value": value},
                    {"name": "other", "value": "other-value"},
                ]
            }
        ),
        encoding="utf-8",
    )
    return path


def gateway_html(gw: dict) -> bytes:
    return (
        "<html><body><script>window.__HATCH_GATEWAY_INIT__="
        + json.dumps(gw, separators=(",", ":"))
        + ";</script></body></html>"
    ).encode("utf-8")


class FakeHTTP:
    def __init__(self, gw_factory=None, token_response=None):
        self.calls: list[tuple[str, str]] = []
        self.gw_factory = gw_factory or (lambda: self.default_gw())
        self.token_response = token_response

    @staticmethod
    def default_gw(iat: int | None = None) -> dict:
        return {
            "gatewayUrl": "https://gw.example.invalid",
            "vmName": "vm-test",
            "authToken": make_jwt(int(time.time()) if iat is None else iat),
        }

    def __call__(self, method, path, jar, body=None, extra=None):
        self.calls.append((method, path))
        if method == "GET" and path == "/":
            return 200, gateway_html(self.gw_factory()), {}
        if path == "/api/hatch/vm/wake":
            return 200, b'{"ok":true}', {}
        if path == "/api/hatch/token":
            if self.token_response is not None:
                return self.token_response(method, path, jar, body)
            return 200, json.dumps({"token": "token-secret-abcdef", "notary_token": "notary-secret-abcdef"}).encode(), {}
        return 404, b"", {}


class FakeAuth:
    def __init__(self, gw=None, token="tok-secret-abcdef", notary="notary-secret-abcdef"):
        self._gw = gw or {"vmName": "vm-test", "gatewayUrl": "https://gw.example.invalid", "authToken": make_jwt(int(time.time()))}
        self._token = token
        self._notary = notary
        self.wakes = 0

    def bootstrap(self, force=False):
        return self._gw

    def token_pair(self, gw):
        return self._token, self._notary

    def wake(self, vm_id, retry=0):
        self.wakes += 1
        return 200

    def secret_values(self):
        return []


class IdentityNoise:
    def encrypt(self, data: bytes) -> bytes:
        return data

    def decrypt(self, data: bytes) -> bytes:
        return data


class FakeNoiseInitiator:
    """Offline 握手替身：只验证 connect 的状态机与重连清理。"""

    def __init__(self):
        self.read_m2 = None
        self.split_called = False
        self.m1_payload = None
        self.m3_sent = False

    def message1(self, payload=b""):
        self.m1_payload = payload
        return b"m1:" + payload

    def read_message2(self, msg):
        self.read_m2 = msg

    def message3(self):
        self.m3_sent = True
        return b"m3"

    def split(self):
        self.split_called = True

    def encrypt(self, data):
        return data

    def decrypt(self, data):
        return data


class FakeWS:
    def __init__(self, frames=None, *, open=True, close_delay=0.0):
        self.frames = list(frames or [])
        self.sent: list[bytes] = []
        self.closed = 0
        self.open = open
        self.close_delay = close_delay

    async def send(self, data):
        self.sent.append(data)

    async def recv(self):
        if self.frames:
            return self.frames.pop(0)
        await asyncio.sleep(3600)

    async def close(self):
        self.closed += 1
        self.open = False
        if self.close_delay:
            await asyncio.sleep(self.close_delay)


def new_gateway() -> Gateway:
    g = Gateway(FakeAuth())
    g.noise = IdentityNoise()
    return g


def response_frames(
    g: Gateway,
    sid: int,
    status: int = 200,
    body: bytes = b"hello",
    cid: int = 4242,
    fragments: int = 1,
) -> list[bytes]:
    """构造 ServiceResponse -> ServiceFrame -> ApplicationResponse 的线格式。"""

    app = pb.f_varint(1, status) + pb.f_bytes(3, body) + pb.f_bool(4, True)
    service_frame = pb.f_varint(1, sid) + pb.f_msg(3, pb.f_bytes(1, app))
    payload = pb.f_bytes(1, service_frame)  # ServiceResponse{1: ServiceFrame}
    if fragments <= 1:
        return g._pack(payload, chunk_id=cid)
    size = max(1, (len(payload) + fragments - 1) // fragments)
    parts = [payload[i * size:(i + 1) * size] for i in range(fragments)]
    parts = [p for p in parts if p]
    total = len(parts)
    return [g.noise.encrypt(pb.noise_frame(cid, i, total, part)) for i, part in enumerate(parts)]


# ---------------------------------------------------------------- auth / cache


def test_account_paths_and_cache_isolation(tmp_path):
    main_cookie = write_cookie(tmp_path, "main", "main-secret-value")
    alt_cookie = write_cookie(tmp_path, "alt", "alt-secret-value")
    assert config.cookie_path("main", tmp_path) == main_cookie
    assert config.cookie_path("alt", tmp_path) == alt_cookie

    http = FakeHTTP()
    main_auth = MuseAuth("main", state_dir=tmp_path, http=http)
    alt_auth = MuseAuth("alt", state_dir=tmp_path, http=http)
    assert main_auth.account == "main"
    assert main_auth.cookie_file == main_cookie
    assert alt_auth.cookie_file == alt_cookie
    assert main_auth.gateway_file.name == "gateway.json"
    assert alt_auth.gateway_file.name == "gateway-alt.json"

    gw = main_auth.bootstrap()
    assert gw["vmName"] == "vm-test"
    assert http.calls == [("GET", "/")]
    assert main_auth.gateway_file.is_file()
    assert not alt_auth.gateway_file.exists()
    cache = json.loads(main_auth.gateway_file.read_text(encoding="utf-8"))
    assert cache["_fleet"]["account"] == "main"
    assert cache["_fleet"]["cookie_fingerprint"] == main_auth.cookie_fingerprint
    assert len(cache["_fleet"]["cookie_fingerprint"]) == 64
    # cookie 值绝不能被写进 gateway 缓存
    assert "main-secret-value" not in json.dumps(cache)

    # 同账号、同 cookie 的第二个 auth 复用缓存，不再发 HTTP
    main_again = MuseAuth("main", state_dir=tmp_path, http=http)
    main_again.bootstrap()
    assert len(http.calls) == 1

    # alt 自己的缓存：需重新 bootstrap，写入独立文件且指纹是 alt 的
    alt_auth.bootstrap()
    assert len(http.calls) == 2
    assert alt_auth.gateway_file.is_file()
    alt_cache = json.loads(alt_auth.gateway_file.read_text(encoding="utf-8"))
    assert alt_cache["_fleet"]["account"] == "alt"
    assert alt_cache["_fleet"]["cookie_fingerprint"] == alt_auth.cookie_fingerprint
    assert alt_cache["_fleet"]["cookie_fingerprint"] != main_auth.cookie_fingerprint

    # 把 main 的缓存挪到 alt 路径（模拟账号不匹配但指纹相同）→ 必须重取
    alt_auth.gateway_file.write_text(main_auth.gateway_file.read_text(encoding="utf-8"), encoding="utf-8")
    alt_again = MuseAuth("alt", state_dir=tmp_path, http=http)
    alt_again.bootstrap()
    assert len(http.calls) == 3
    fixed = json.loads(alt_auth.gateway_file.read_text(encoding="utf-8"))
    assert fixed["_fleet"]["account"] == "alt"

    # 显式 cookie_file 不影响按账号隔离的 gateway 缓存路径
    odd = MuseAuth("alt", cookie_file=main_cookie, state_dir=tmp_path, http=http)
    assert odd.gateway_file == alt_auth.gateway_file
    odd.bootstrap()
    assert len(http.calls) == 4


def test_fingerprint_mismatch_expired_jwt_and_legacy_cache_rebootstrap(tmp_path):
    write_cookie(tmp_path, "main", "value-one")
    http = FakeHTTP()
    auth1 = MuseAuth("main", state_dir=tmp_path, http=http)
    auth1.bootstrap()
    assert len(http.calls) == 1

    # cookie 值变化 → 指纹失配 → 重取
    write_cookie(tmp_path, "main", "value-two")
    auth2 = MuseAuth("main", state_dir=tmp_path, http=http)
    assert auth2.cookie_fingerprint != auth1.cookie_fingerprint
    auth2.bootstrap()
    assert len(http.calls) == 2
    cache = json.loads(auth2.gateway_file.read_text(encoding="utf-8"))
    assert cache["_fleet"]["cookie_fingerprint"] == auth2.cookie_fingerprint

    # 缓存里的 JWT iat 超过 600s → 重取；新拿到的又是过期 token，下次仍重取
    expired = {"gatewayUrl": "https://gw", "vmName": "vm-old", "authToken": make_jwt(int(time.time()) - 601)}
    http_expired = FakeHTTP(gw_factory=lambda: expired)
    write_cookie(tmp_path, "exp", "exp-cookie")
    a = MuseAuth("exp", state_dir=tmp_path, http=http_expired)
    a.bootstrap()
    assert len(http_expired.calls) == 1
    b = MuseAuth("exp", state_dir=tmp_path, http=http_expired)
    b.bootstrap()
    assert len(http_expired.calls) == 2
    # JWT 恰好 599s 仍然有效
    fresh = {"gatewayUrl": "https://gw", "vmName": "vm-fresh", "authToken": make_jwt(int(time.time()) - 599)}
    http_fresh = FakeHTTP(gw_factory=lambda: fresh)
    write_cookie(tmp_path, "fresh", "fresh-cookie")
    MuseAuth("fresh", state_dir=tmp_path, http=http_fresh).bootstrap()
    c = MuseAuth("fresh", state_dir=tmp_path, http=http_fresh)
    c.bootstrap()
    assert len(http_fresh.calls) == 1

    # 旧格式（没有 _fleet 元数据）不可复用
    write_cookie(tmp_path, "legacy", "legacy-cookie")
    legacy_path = config.gateway_cache_path("legacy", tmp_path)
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(
        json.dumps({"gatewayUrl": "https://gw", "vmName": "vm", "authToken": make_jwt(int(time.time()))}),
        encoding="utf-8",
    )
    http_legacy = FakeHTTP()
    l = MuseAuth("legacy", state_dir=tmp_path, http=http_legacy)
    l.bootstrap()
    assert len(http_legacy.calls) == 1


def test_bootstrap_failure_and_force(tmp_path):
    cookie = write_cookie(tmp_path)
    calls = []

    def failing_http(method, path, jar, body=None, extra=None):
        calls.append((method, path))
        return 403, b"<html>forbidden</html>", {}

    auth = MuseAuth("main", cookie_file=cookie, state_dir=tmp_path, http=failing_http)
    with pytest.raises(AuthError) as excinfo:
        auth.bootstrap()
    assert "403" in str(excinfo.value)
    assert "cookie-secret-value" not in str(excinfo.value)

    http = FakeHTTP()
    auth2 = MuseAuth("main", state_dir=tmp_path, http=http)
    auth2.bootstrap()
    assert len(http.calls) == 1
    auth2.bootstrap(force=True)
    assert len(http.calls) == 2


def test_token_pair_errors_do_not_leak(tmp_path):
    write_cookie(tmp_path, "main", "cookie-secret-value")
    leak_body = b'{"token":"LEAKME-TOKEN-VALUE","notary_token":"LEAKME-NOTARY"}'
    auth = MuseAuth("main", state_dir=tmp_path, http=FakeHTTP(token_response=lambda *a: (500, leak_body, {})))
    with pytest.raises(AuthError) as excinfo:
        auth.token_pair({"gatewayUrl": "https://gw", "vmName": "vm"})
    assert "LEAKME" not in str(excinfo.value)
    assert "cookie-secret-value" not in repr(auth)
    # secret_values() 是给日志脱敏用的内存列表，可包含秘密；但 repr/异常不能有
    assert "cookie-secret-value" in auth.secret_values()

    ok_auth = MuseAuth("main", state_dir=tmp_path, http=FakeHTTP())
    token, notary = ok_auth.token_pair({"gatewayUrl": "https://gw", "vmName": "vm"})
    assert token == "token-secret-abcdef" and notary == "notary-secret-abcdef"
    assert jwt_iat(token) == 0  # 非 JWT 形态安全返回 0
    assert "token-secret-abcdef" not in repr(ok_auth)


def test_describe_local_state_never_leaks_secrets(tmp_path):
    write_cookie(tmp_path, "alt", "alt-cookie-leak-check")
    http = FakeHTTP()
    auth = MuseAuth("alt", state_dir=tmp_path, http=http)
    auth.bootstrap()
    info = describe_local_state("alt", state_dir=tmp_path)
    dumped = json.dumps(info, ensure_ascii=False)
    assert info["account"] == "alt"
    assert info["cookie_exists"] is True
    assert info["cookie_count"] == 2
    assert info["has_hatch_sess"] is True
    assert info["gateway_cache_exists"] is True
    assert info["gateway_cache_valid"] is True
    assert info["gateway_token_age_s"] is not None
    assert "alt-cookie-leak-check" not in dumped
    cache = json.loads(auth.gateway_file.read_text(encoding="utf-8"))
    assert cache["authToken"] not in dumped
    assert "token-secret-abcdef" not in dumped

    # cookie 变化后本地状态立刻显示指纹失配
    write_cookie(tmp_path, "alt", "changed-cookie-value")
    info2 = describe_local_state("alt", state_dir=tmp_path)
    assert info2["gateway_cache_valid"] is False
    assert info2["gateway_cache_reason"] == "cookie_fingerprint_mismatch"

    missing = describe_local_state("ghost", state_dir=tmp_path)
    assert missing["cookie_exists"] is False
    assert missing["gateway_cache_exists"] is False
    assert missing["gateway_cache_reason"] == "missing"

    with pytest.raises(AuthError):
        MuseAuth("ghost", state_dir=tmp_path, http=http)


def test_redact_text_removes_secrets_and_shapes():
    secret = "SUPER-SECRET-COOKIE-VALUE-123"
    token = "tok-SECRET-abcdef-987"
    jwt = make_jwt(int(time.time()))
    raw = (
        f"connect failed url=wss://x?auth_token={token}&notary_token=N2SECRET\n"
        f"Cookie: hatch_sess={secret}; other=xyz\nAuthorization: Bearer {token}\n"
        f"jwt={jwt} cookie_value={secret}"
    )
    out = redact_text(raw, [secret, token])
    for forbidden in (secret, token, jwt, "N2SECRET", "other=xyz"):
        assert forbidden not in out
    assert "auth_token=***" in out
    assert "Authorization:***" in out and "Bearer" not in out
    assert "Cookie: ***" in out
    assert redact_text("nothing secret here") == "nothing secret here"


# ---------------------------------------------------------------- framing


def test_unpack_reassembles_out_of_order_and_reused_zero_chunk_id():
    g = new_gateway()
    payload = bytes(range(256)) * 600  # > 65489 -> 3 frames
    frames = g._pack(payload, chunk_id=123456)
    assert len(frames) >= 3
    assert g._unpack(frames[-1]) == []
    assert g._unpack(frames[1]) == []
    assert g._unpack(frames[0]) == [payload]
    assert g._asm == {}
    with pytest.raises(ProtocolError, match="重复分片"):
        g._unpack(frames[0])

    # 实测服务端未分片消息会重复使用 chunk_id=0，不能误判为重复分片
    for data in (b"first", b"second"):
        one = g._pack(data, chunk_id=0)
        assert len(one) == 1
        assert g._unpack(one[0]) == [data]


def test_unpack_rejects_duplicate_and_bad_index_total():
    frames = new_gateway()._pack(b"x" * (transport.FRAME_CHUNK_SIZE + 10), chunk_id=101)
    g = new_gateway()
    assert g._unpack(frames[0]) == []
    with pytest.raises(ProtocolError, match="重复分片"):
        g._unpack(frames[0])
    # 同一正在重组的分片状态仍在；补上其它片仍可完成
    g2 = new_gateway()
    assert g2._unpack(frames[0]) == []
    assert g2._unpack(frames[1]) == [b"x" * (transport.FRAME_CHUNK_SIZE + 10)]

    g3 = new_gateway()
    # 非法序号
    with pytest.raises(ProtocolError, match="非法分片序号"):
        g3._unpack(g3.noise.encrypt(pb.noise_frame(5, 2, 2, b"x")))
    # 非法总数
    with pytest.raises(ProtocolError, match="非法分片总数"):
        g3._unpack(g3.noise.encrypt(pb.noise_frame(5, 0, 0, b"x")))
    # 同一 chunk_id 的 total 不一致
    with pytest.raises(ProtocolError, match="总数不一致"):
        g3._unpack(g3.noise.encrypt(pb.noise_frame(7, 0, 3, b"a")))
        g3._unpack(g3.noise.encrypt(pb.noise_frame(7, 1, 2, b"b")))


def test_unpack_detects_missing_fragments():
    g = new_gateway()
    frames = g._pack(b"y" * (transport.FRAME_CHUNK_SIZE + 5), chunk_id=202)
    assert g._unpack(frames[0]) == []
    assert g.missing_chunks() == {202: [1]}
    with pytest.raises(ProtocolError, match="分片缺失"):
        g._fail_incomplete("test timeout")
    assert g._asm == {}
    # 没有未完成分片时不抛
    g._fail_incomplete("nothing")


# ---------------------------------------------------------------- Gateway.request


def test_gateway_request_reassembles_buffers_stray_and_close():
    g = new_gateway()
    stray = response_frames(g, sid=999, body=b"other", cid=1111)
    good = response_frames(g, sid=3, body=b"hello-world", cid=2222, fragments=2)
    assert len(good) >= 2
    ws = FakeWS([stray[0], good[0], good[1]])
    g.ws = ws

    async def main():
        r = await g.request("daemon", "GET", "/identity", timeout=1.0)
        assert r["status"] == 200
        assert r["body"] == b"hello-world"
        assert isinstance(r["headers"], list)
        # 其它 stream 的响应被缓存而非静默丢弃
        assert len(g._buffered.get(999, [])) == 1
        assert len(g.recv_buf) == 1
        assert len(ws.sent) >= 1
        await g.close()
        assert ws.closed == 1
        assert g.ws is None
        await g.close()  # 幂等
        assert ws.closed == 1

    asyncio.run(main())


def test_gateway_request_timeout_is_explicit_rpc_timeout():
    g = new_gateway()
    ws = FakeWS([])
    g.ws = ws

    async def main():
        with pytest.raises(RpcTimeout) as excinfo:
            await g.request("daemon", "GET", "/identity", timeout=0.02)
        exc = excinfo.value
        assert isinstance(exc, TimeoutError)
        assert exc.timeout == 0.02
        assert exc.partial["timeout"] is True
        assert exc.partial["status"] is None
        # 超时后连接状态不可信：ws/noise 已丢弃、旧 ws 已尽力关闭、stream 标记关闭
        assert g.ws is None and g.noise is None
        assert ws.closed == 1 and ws.open is False
        assert g._asm == {}
        assert 3 in g._abandoned and 3 not in g._buffered
        await g.close()

    asyncio.run(main())


def test_gateway_request_missing_or_duplicated_fragment_raises_protocol_error():
    g = new_gateway()
    frames = response_frames(g, sid=3, body=b"hello-world-fragmented", cid=3333, fragments=2)
    assert len(frames) >= 2
    g.ws = FakeWS([frames[0]])

    async def missing():
        with pytest.raises(ProtocolError, match="分片缺失"):
            await g.request("daemon", "GET", "/identity", timeout=0.02)
        assert g.ws is None and g.noise is None
        await g.close()

    asyncio.run(missing())

    g2 = new_gateway()
    frames2 = response_frames(g2, sid=3, body=b"hello-world-fragmented", cid=4444, fragments=2)
    g2.ws = FakeWS([frames2[0], frames2[0]])

    async def duplicate():
        with pytest.raises(ProtocolError, match="重复分片"):
            await g2.request("daemon", "GET", "/identity", timeout=0.1)
        await g2.close()

    asyncio.run(duplicate())


def test_gateway_reset_is_explicit_non_success():
    g = new_gateway()
    # ServiceFrame{1: sid, 5: Reset{1: code, 2: reason}}
    reset = pb.f_varint(1, 3) + pb.f_msg(5, pb.f_varint(1, 502) + pb.f_str(2, "boom"))
    payload = pb.f_bytes(1, reset)
    g.ws = FakeWS(g._pack(payload, chunk_id=555))

    async def main():
        r = await g.request("daemon", "GET", "/identity", timeout=1.0)
        assert r["status"] == -1
        assert r["reset"]["code"] == 502
        assert r["reset"]["reason"] == "boom"
        await g.close()

    asyncio.run(main())


def test_gateway_cancelled_request_cleans_stream_and_discards_connection():
    async def main():
        g = new_gateway()
        ws = FakeWS([])
        g.ws = ws
        task = asyncio.create_task(g.request("daemon", "GET", "/identity", timeout=10.0))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
        # 取消必须 re-raise，同时清理当前 stream 与坏连接
        assert g.ws is None and g.noise is None
        assert ws.closed == 1 and ws.open is False
        assert g._asm == {}
        assert 3 in g._abandoned
        assert 3 not in g._buffered
        # 被取消的 stream 不应把晚到帧再缓冲
        g._route_stray(3, {"kind": "body_chunk", "stream_id": 3})
        assert 3 not in g._buffered
        assert len(g.recv_buf) == 0
        await g.close()

    asyncio.run(main())


def test_gateway_completed_stream_drops_late_frames_and_buffer_is_bounded():
    g = new_gateway()
    first = response_frames(g, sid=3, body=b"one", cid=11)[0]
    late_for_closed = response_frames(g, sid=3, body=b"late", cid=12)[0]
    second = response_frames(g, sid=4, body=b"two", cid=13)[0]
    g.ws = FakeWS([first, late_for_closed, second])

    async def main():
        r1 = await g.request("daemon", "GET", "/identity", timeout=1.0)
        assert r1["body"] == b"one"
        assert 3 in g._abandoned and 3 not in g._buffered
        r2 = await g.request("daemon", "GET", "/identity", timeout=1.0)
        assert r2["body"] == b"two"
        # 正常完成的 sid=3 的晚到响应被丢弃，而不是塞进缓冲或 recv_buf
        assert 3 not in g._buffered
        assert all(d.get("stream_id") != 3 for d in g.recv_buf)
        # 未知 stream 的缓冲键数量有界（淘汰最早的键）
        for sid in range(1000, 1000 + transport._BUFFERED_MAX_STREAMS * 3):
            g._route_stray(sid, {"kind": "body_chunk", "stream_id": sid, "data": b"", "end_body": False})
        assert len(g._buffered) <= transport._BUFFERED_MAX_STREAMS
        assert len(g.recv_buf) <= g.recv_buf.maxlen
        await g.close()

    asyncio.run(main())


def test_gateway_close_does_not_hang_on_bad_connection(monkeypatch):
    monkeypatch.setattr(transport, "_WS_CLOSE_TIMEOUT", 0.05)
    g = new_gateway()
    ws = FakeWS([], close_delay=10.0)
    g.ws = ws

    async def main():
        loop = asyncio.get_running_loop()
        started = loop.time()
        await asyncio.wait_for(g.close(), timeout=1.0)
        assert loop.time() - started < 0.8
        assert g.ws is None and g.noise is None

    asyncio.run(main())
    assert ws.closed == 1


def test_gateway_connect_reuses_only_open_ws_and_can_reconnect(monkeypatch):
    created: list[FakeWS] = []

    async def fake_ws_connect(uri, headers, timeout):
        ws = FakeWS([b"m2"])
        created.append(ws)
        return ws

    monkeypatch.setattr(transport, "_ws_connect", fake_ws_connect)
    monkeypatch.setattr(transport, "NoiseXXInitiator", FakeNoiseInitiator)
    g = Gateway(FakeAuth())

    async def main():
        await g.connect(timeout=0.1)
        assert len(created) == 1 and g.ws is created[0]
        assert isinstance(g.noise, FakeNoiseInitiator)
        assert g.noise.split_called is True
        assert g.noise.read_m2 == b"m2"
        # ws 确认 OPEN 且 noise 存在：复用
        await g.connect(timeout=0.1)
        assert len(created) == 1 and g.ws is created[0]
        # ws 已关闭（open=False）：不复用，重建
        created[0].open = False
        await g.connect(timeout=0.1)
        assert len(created) == 2 and g.ws is created[1]
        assert created[0].open is False
        # noise 缺失：同样不复用，重建
        g.noise = None
        await g.connect(timeout=0.1)
        assert len(created) == 3 and g.ws is created[2]
        # 请求超时会把连接标记失效；之后 connect 能再次重建
        with pytest.raises(RpcTimeout):
            await g.request("daemon", "GET", "/identity", timeout=0.02)
        assert g.ws is None and g.noise is None
        await g.connect(timeout=0.1)
        assert len(created) == 4 and g.ws is created[3]
        await g.close()
        assert created[3].closed == 1

    asyncio.run(main())


def test_gateway_connect_failure_redacts_token_in_logs_and_exception(monkeypatch, caplog):
    secret_token = "TOPSECRET-TOKEN-abcdef"
    secret_notary = "TOPSECRET-NOTARY-xyz"
    auth = FakeAuth(token=secret_token, notary=secret_notary)
    caplog.set_level(logging.WARNING, logger="fleet.work.transport")

    async def fake_ws_connect(uri, headers, timeout):
        raise ConnectionError(f"handshake to {uri} failed")

    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(transport, "_ws_connect", fake_ws_connect)
    g = Gateway(auth, sleep=fake_sleep, max_attempts=2)
    with pytest.raises(GatewayConnectError) as excinfo:
        asyncio.run(g.connect(timeout=0.01))
    text = str(excinfo.value) + "\n" + caplog.text
    assert secret_token not in text
    assert secret_notary not in text
    assert "auth_token=***" in caplog.text
    assert "notary_token=***" in caplog.text
    assert g.ws is None and g.noise is None
    assert auth.wakes == 1
