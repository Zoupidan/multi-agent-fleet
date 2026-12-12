#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Plexi/Noise 线格式编解码（muse hatch gateway）。

消息结构（从 bundle 里的 FileDescriptorProto 还原）:

  NoiseTransportFrame { 1:int64 chunk_id  2:int32 chunk_index  3:int32 total_chunks  4:bytes payload }
  ServiceFrame        { 1:int64 stream_id  2:ServiceRequest request  3:ServiceResponse response
                        4:BodyChunk body_chunk  5:Reset reset }
  ServiceRequest      { 1:int32 service  2:bytes payload }
  ServiceResponse     { 1:bytes payload }
  ApplicationRequest  { 1:string verb  2:string path  3:repeated Header headers  4:bytes body  5:bool end_body }
  ApplicationResponse { 1:int32 status  2:repeated Header headers  3:bytes body  4:bool end_body }
  BodyChunk           { 1:bytes data  2:bool end_body }
  Header              { 1:string key  2:string value }
"""

from __future__ import annotations

# ---------------------------------------------------------------- 编码

def _varint(n: int) -> bytes:
    if n < 0:
        n += 1 << 64
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _key(field: int, wt: int) -> bytes:
    return _varint((field << 3) | wt)


def f_varint(field: int, value: int) -> bytes:
    return _key(field, 0) + _varint(value)


def f_bytes(field: int, value: bytes) -> bytes:
    return _key(field, 2) + _varint(len(value)) + value


def f_str(field: int, value: str) -> bytes:
    return f_bytes(field, value.encode())


def f_msg(field: int, body: bytes) -> bytes:
    return f_bytes(field, body)


def f_bool(field: int, value: bool) -> bytes:
    return f_varint(field, 1 if value else 0)


# ---------------------------------------------------------------- 解码

def decode(buf: bytes) -> dict[int, list]:
    out: dict[int, list] = {}
    i = 0
    while i < len(buf):
        k, i = _read_varint(buf, i)
        field, wt = k >> 3, k & 7
        if wt == 0:
            v, i = _read_varint(buf, i)
        elif wt == 2:
            n, i = _read_varint(buf, i)
            v = buf[i:i + n]
            i += n
        elif wt == 5:
            v = buf[i:i + 4]
            i += 4
        elif wt == 1:
            v = buf[i:i + 8]
            i += 8
        else:
            raise ValueError(f"unsupported wire type {wt} at {i}")
        out.setdefault(field, []).append(v)
    return out


def _read_varint(buf: bytes, i: int):
    r = s = 0
    while True:
        b = buf[i]
        i += 1
        r |= (b & 0x7F) << s
        s += 7
        if not b & 0x80:
            return r, i


def one(d: dict, field: int, default=None):
    v = d.get(field)
    return v[0] if v else default


# ---------------------------------------------------------------- 消息

SERVICE = {"daemon": 0, "sentinel": 1, "vault": 2, "authd": 3, "ssh_access": 4, "yolk": 5}


def noise_frame(chunk_id: int, chunk_index: int, total: int, payload: bytes) -> bytes:
    return (f_varint(1, chunk_id) + f_varint(2, chunk_index)
            + f_varint(3, total) + f_bytes(4, payload))


def parse_noise_frame(buf: bytes) -> dict:
    d = decode(buf)
    return {"chunk_id": one(d, 1, 0), "chunk_index": one(d, 2, 0),
            "total_chunks": one(d, 3, 1), "payload": one(d, 4, b"")}


def application_request(verb: str, path: str, headers: list[tuple[str, str]],
                        body: bytes = b"", end_body: bool = True) -> bytes:
    out = f_str(1, verb) + f_str(2, path)
    for k, v in headers:
        out += f_msg(3, f_str(1, k) + f_str(2, v))
    if body:
        out += f_bytes(4, body)
    out += f_bool(5, end_body)
    return out


def service_request(service: int, payload: bytes) -> bytes:
    """外层信封：ServiceRequest{1:service, 2:payload}。payload 是 ServiceFrame 字节。"""
    return f_varint(1, service) + f_bytes(2, payload)


def service_frame_request(stream_id: int, app_request: bytes) -> bytes:
    """ServiceFrame{1:stream_id, 2:ApplicationRequest}。"""
    return f_varint(1, stream_id) + f_msg(2, app_request)


def wrap_request(service: int, stream_id: int, app_request: bytes) -> bytes:
    return service_request(service, service_frame_request(stream_id, app_request))


def parse_service_response(buf: bytes) -> dict:
    """ServiceResponse{1:payload} -> 内层 ServiceFrame。"""
    d = decode(buf)
    inner = one(d, 1, b"")
    return parse_service_frame(inner)


def parse_service_frame(buf: bytes) -> dict:
    d = decode(buf)
    out = {"stream_id": one(d, 1, 0)}
    if 2 in d:
        sr = decode(one(d, 2))
        out["kind"] = "request"
        out["service"] = one(sr, 1, 0)
        out["payload"] = one(sr, 2, b"")
    elif 3 in d:
        raw = one(d, 3)
        sub = decode(raw)
        # 兼容两种封装：ServiceResponse{1:payload} 或直接 ApplicationResponse
        if set(sub) == {1} and isinstance(sub[1][0], bytes):
            out["payload"] = sub[1][0]
        else:
            out["payload"] = raw
        out["kind"] = "response"
    elif 4 in d:
        bc = decode(one(d, 4))
        out["kind"] = "body_chunk"
        out["data"] = one(bc, 1, b"")
        out["end_body"] = bool(one(bc, 2, 0))
    elif 5 in d:
        rs = decode(one(d, 5))
        out["kind"] = "reset"
        out["code"] = one(rs, 1, 0)
        out["reason"] = one(rs, 2, b"").decode("utf-8", "replace")
    return out


def parse_application_response(buf: bytes) -> dict:
    d = decode(buf)
    headers = []
    for raw in d.get(2, []):
        h = decode(raw)
        headers.append((one(h, 1, b"").decode(), one(h, 2, b"").decode()))
    return {
        "status": one(d, 1, 0),
        "headers": headers,
        "body": one(d, 3, b""),
        "end_body": bool(one(d, 4, 0)),
    }
