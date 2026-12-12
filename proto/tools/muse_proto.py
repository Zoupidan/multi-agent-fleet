#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Muse 协议层客户端：cookie 登录 → gateway 引导 → Noise_XX → Plexi RPC。

不驱动浏览器、不截图、不注入页面。全部走 HTTPS + WSS。

用法：
  python tools/muse_proto.py status
  python tools/muse_proto.py identity
  python tools/muse_proto.py call --method chat.history
  python tools/muse_proto.py raw --verb GET --path /identity --service daemon
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plexilite as pb
from noise_xx import NoiseXXInitiator

BASE = "https://muse.ai"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT.parent / "state"        # 整个仓库共用一个 state/
COOKIE_FILE = STATE / "auth/muse.cookies.json"
GATEWAY_FILE = STATE / "auth/gateway.json"
METHODS_FILE = STATE / "methods.json"


# ---------------------------------------------------------------- HTTP

def _http(method: str, path: str, jar: str, body: dict | None = None,
          extra: dict | None = None) -> tuple[int, bytes, dict]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "User-Agent": UA, "Cookie": jar, "Accept": "*/*",
        "Accept-Encoding": "gzip", "Origin": BASE, "Referer": BASE + "/",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    headers.update(extra or {})
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return r.status, raw, dict(r.headers)
    except urllib.error.HTTPError as e:
        raw = e.read()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return e.code, raw, dict(e.headers)


class MuseAuth:
    def __init__(self, cookie_file: Path = COOKIE_FILE):
        self.data = json.loads(cookie_file.read_text(encoding="utf-8"))
        self.jar = "; ".join(f"{c['name']}={c['value']}" for c in self.data["cookies"])

    def bootstrap(self, force: bool = False) -> dict:
        if GATEWAY_FILE.exists() and not force:
            gw = json.loads(GATEWAY_FILE.read_text(encoding="utf-8"))
            iat = _jwt_iat(gw.get("authToken", ""))
            if iat and time.time() - iat < 600:
                return gw
        status, raw, _ = _http("GET", "/", self.jar)
        if status != 200:
            raise RuntimeError(f"GET / -> {status}")
        html = raw.decode("utf-8", "replace")
        gw = _extract_gateway_init(html)
        GATEWAY_FILE.parent.mkdir(parents=True, exist_ok=True)
        GATEWAY_FILE.write_text(json.dumps(gw, ensure_ascii=False, indent=2), encoding="utf-8")
        return gw

    def wake(self, vm_id: str, retry: int = 0) -> int:
        """唤醒/注册 VM（edge 的 ip registry 靠它补条目）。"""
        status, raw, _ = _http("POST", "/api/hatch/vm/wake", self.jar,
                               {"vm_id": vm_id, "retry_count": retry,
                                "wake_trigger": "protocol-client"})
        return status

    def token_pair(self, gw: dict) -> tuple[str, str]:
        status, raw, _ = _http("POST", "/api/hatch/token", self.jar,
                               {"vmAddress": gw.get("gatewayUrl", ""),
                                "vmName": gw.get("vmName")})
        if status != 200:
            raise RuntimeError(f"/api/hatch/token -> {status}: {raw[:200]!r}")
        j = json.loads(raw)
        return j["token"], j["notary_token"]

    def notary(self, vm_name: str) -> str:
        status, raw, _ = _http("POST", "/api/hatch/noise-notary-token", self.jar,
                               {"vmName": vm_name})
        if status != 200:
            raise RuntimeError(f"notary -> {status}: {raw[:200]!r}")
        tok = json.loads(raw)["notaryToken"]
        (STATE / "auth/notary.json").write_text(json.dumps({"notaryToken": tok}))
        return tok


def _jwt_iat(token: str) -> int:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        import base64
        return int(json.loads(base64.urlsafe_b64decode(payload)).get("iat", 0))
    except Exception:
        return 0


def _extract_gateway_init(html: str) -> dict:
    marker = "__HATCH_GATEWAY_INIT__="
    i = html.find(marker)
    if i < 0:
        raise RuntimeError("gateway init not found (cookie 失效?)")
    line = html[i + len(marker):].split("\n", 1)[0].replace('\\"', '"')
    obj, _ = json.JSONDecoder().raw_decode(line[line.index("{"):])
    return obj


# ---------------------------------------------------------------- Gateway

class Gateway:
    def __init__(self, auth: MuseAuth, app_id: str = "hatch-web", app_version: str = "2"):
        self.auth = auth
        self.gw = auth.bootstrap()
        self.app_id = app_id
        self.app_version = app_version
        self.ws = None
        self.noise: NoiseXXInitiator | None = None
        self.send_q: list[bytes] = []
        self.recv_buf: list[dict] = []
        self._asm: dict[int, dict] = {}
        self._stream = 3

    def url(self, token: str, notary: str) -> str:
        vm = self.gw["vmName"]
        q = (f"vm_id={urllib.parse.quote(vm)}"
             f"&auth_token={urllib.parse.quote(token)}"
             f"&notary_token={urllib.parse.quote(notary)}"
             f"&app_id={urllib.parse.quote(self.app_id)}"
             f"&app_version={self.app_version}"
             f"&request_id={uuid.uuid4()}")
        return f"wss://hatch.metaaivm.com/v1/noise?{q}"

    async def connect(self, timeout: float = 25.0):
        import asyncio
        import websockets

        vm = self.gw["vmName"]
        headers = {"Origin": BASE, "User-Agent": UA}
        last = None
        for attempt in range(5):
            if attempt:
                st = self.auth.wake(vm, retry=attempt)
                print(f"[gateway] wake -> {st}", file=sys.stderr)
                await asyncio.sleep(2.0 * attempt)
            try:
                token, notary = self.auth.token_pair(self.gw)
                self.ws = await websockets.connect(self.url(token, notary),
                                                   additional_headers=headers,
                                                   open_timeout=timeout, close_timeout=5,
                                                   max_size=64 * 1024 * 1024)
                print("[gateway] ws open", file=sys.stderr)
                break
            except Exception as exc:  # noqa: BLE001
                last = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                print(f"[gateway] connect attempt {attempt + 1} failed: "
                      f"{type(exc).__name__} {status} {str(exc)[:200]}", file=sys.stderr)
        else:
            raise last
        self.noise = NoiseXXInitiator()
        nonce = os.urandom(32)
        # 客户端 nonce：protobuf 字段1 bytes（tag 0x0A, len 0x20）
        await self.ws.send(self.noise.message1(b"\x0a\x20" + nonce))
        m2 = await asyncio.wait_for(self.ws.recv(), timeout)
        if isinstance(m2, str):
            raise RuntimeError(f"server sent text during handshake: {m2[:200]}")
        self.noise.read_message2(m2)
        await self.ws.send(self.noise.message3())
        self.noise.split()
        return self

    # ---------- framing

    def _pack(self, payload: bytes, chunk_id: int | None = None) -> list[bytes]:
        cid = chunk_id if chunk_id is not None else int.from_bytes(
            uuid.uuid4().bytes[:8], "big", signed=True)
        chunk = 65489
        total = max(1, (len(payload) + chunk - 1) // chunk)
        frames = []
        for idx in range(total):
            part = payload[idx * chunk:(idx + 1) * chunk] if payload else b""
            raw = pb.noise_frame(cid, idx, total, part)
            frames.append(self.noise.encrypt(raw))
        return frames

    def _unpack(self, frame: bytes) -> list[bytes]:
        """解密一帧并重组 chunk（同一个 ServiceFrame 可能被切成 ≤256 片）。"""
        raw = self.noise.decrypt(frame)
        nf = pb.parse_noise_frame(raw)
        cid = nf["chunk_id"]
        st = self._asm.setdefault(cid, {"total": nf["total_chunks"], "parts": {}})
        st["parts"][nf["chunk_index"]] = nf["payload"]
        if len(st["parts"]) < st["total"]:
            return []
        del self._asm[cid]
        return [b"".join(st["parts"][i] for i in range(st["total"]))]

    # ---------- RPC

    async def request(self, service: str, verb: str, path: str,
                      headers: list[tuple[str, str]] | None = None,
                      body: bytes = b"", collect: bool = True,
                      timeout: float = 60.0) -> dict:
        import asyncio

        sid = self._stream
        self._stream += 1
        hdrs = [("content-type", "application/json")] + list(headers or [])
        app = pb.application_request(verb, path, hdrs, body, True)
        frame = pb.wrap_request(pb.SERVICE.get(service, 0), sid, app)
        for f in self._pack(frame):
            await self.ws.send(f)

        chunks: list[bytes] = []
        status = None
        resp_headers: list = []
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msg = await asyncio.wait_for(self.ws.recv(), timeout=max(0.5, deadline - time.time()))
            except asyncio.TimeoutError:
                break
            if isinstance(msg, str):
                continue
            for payload in self._unpack(msg):
                d = pb.parse_service_response(payload)
                if d.get("stream_id") != sid:
                    self.recv_buf.append(d)
                    continue
                if d["kind"] == "response":
                    r = pb.parse_application_response(d["payload"])
                    status = r["status"]
                    resp_headers = r["headers"]
                    if r["body"]:
                        chunks.append(r["body"])
                    if r["end_body"]:
                        return {"status": status, "headers": resp_headers,
                                "body": b"".join(chunks)}
                elif d["kind"] == "body_chunk":
                    if d.get("data"):
                        chunks.append(d["data"])
                    if d.get("end_body"):
                        return {"status": status, "headers": resp_headers,
                                "body": b"".join(chunks)}
                elif d["kind"] == "reset":
                    return {"status": -1, "reset": d, "body": b"".join(chunks)}
        return {"status": status, "headers": resp_headers, "body": b"".join(chunks),
                "timeout": True}

    async def close(self):
        if self.ws:
            await self.ws.close()

