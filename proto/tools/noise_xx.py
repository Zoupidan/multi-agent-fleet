#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Noise_XX_25519_AESGCM_SHA256 —— 与 Muse hatch gateway 完全一致的握手实现。

逆向来源：muse.ai 前端 chunk `0dcbah224elen.js`（235327 模块）。
  * protocol name 长度恰 32，直接当 h 初值，再 mixHash(空)
  * HKDF：prk = HMAC(ck, ikm)，out1 = HMAC(prk, 0x01)，out2 = HMAC(prk, out1||0x02)
  * CipherState：AES-256-GCM，nonce = 4 字节 0 + 8 字节大端计数器
  * mixHash = SHA256(h || data)；encryptAndHash 的 AD = 当前 h
  * split 后 initiator 取 [k1=send, k2=recv]

本文件自带 responder 实现，仅用于自测（--self-test）。
"""

from __future__ import annotations

import hashlib
import hmac
import os

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

PROTOCOL = b"Noise_XX_25519_AESGCM_SHA256"


def dh(priv: X25519PrivateKey, pub: bytes) -> bytes:
    return priv.exchange(X25519PublicKey.from_public_bytes(pub))


def pub_of(priv: X25519PrivateKey) -> bytes:
    return priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def hkdf(ck: bytes, ikm: bytes, n: int = 2) -> list[bytes]:
    prk = hmac.new(ck, ikm, hashlib.sha256).digest()
    out, t = [], b""
    i = 1
    while len(out) < n:
        t = hmac.new(prk, t + bytes([i]), hashlib.sha256).digest()
        out.append(t)
        i += 1
    return out[:n]


class CipherState:
    def __init__(self, key: bytes | None = None):
        self.key = key
        self.n = 0

    def _nonce(self, n: int) -> bytes:
        return b"\x00\x00\x00\x00" + n.to_bytes(8, "big")

    def encrypt(self, ad: bytes, data: bytes) -> bytes:
        if self.key is None:
            return data
        out = AESGCM(self.key).encrypt(self._nonce(self.n), data, ad)
        self.n += 1
        return out

    def decrypt(self, ad: bytes, data: bytes) -> bytes:
        if self.key is None:
            return data
        out = AESGCM(self.key).decrypt(self._nonce(self.n), data, ad)
        self.n += 1
        return out


class SymmetricState:
    def __init__(self):
        h = bytearray(32)
        h[: len(PROTOCOL)] = PROTOCOL
        self.h = bytes(h)
        self.ck = self.h
        self.cs = CipherState()
        self.mix_hash(b"")

    def mix_hash(self, data: bytes) -> None:
        self.h = hashlib.sha256(self.h + data).digest()

    def mix_key(self, ikm: bytes) -> None:
        self.ck, k = hkdf(self.ck, ikm, 2)
        self.cs = CipherState(k)

    def encrypt_and_hash(self, data: bytes) -> bytes:
        out = self.cs.encrypt(self.h, data)
        self.mix_hash(out)
        return out

    def decrypt_and_hash(self, data: bytes) -> bytes:
        out = self.cs.decrypt(self.h, data)
        self.mix_hash(data)
        return out

    def split(self) -> tuple[CipherState, CipherState]:
        k1, k2 = hkdf(self.ck, b"", 2)
        return CipherState(k1), CipherState(k2)


class NoiseXXInitiator:
    """Noise_XX 发起方（浏览器/客户端的角色）。"""

    def __init__(self, static_priv: X25519PrivateKey | None = None):
        self.ss = SymmetricState()
        self.s = static_priv or X25519PrivateKey.generate()
        self.e = X25519PrivateKey.generate()
        self.rs: bytes | None = None
        self.send_cs: CipherState | None = None
        self.recv_cs: CipherState | None = None

    def message1(self, payload: bytes = b"") -> bytes:
        e_pub = pub_of(self.e)
        self.ss.mix_hash(e_pub)
        return e_pub + self.ss.encrypt_and_hash(payload)

    def read_message2(self, msg: bytes) -> bytes:
        if len(msg) < 96:
            raise ValueError(f"message2 too short: {len(msg)}")
        re = msg[:32]
        self.re = re
        self.ss.mix_hash(re)
        self.ss.mix_key(dh(self.e, re))
        rs = self.ss.decrypt_and_hash(msg[32:80])
        self.rs = rs
        self.ss.mix_key(dh(self.e, rs))
        return self.ss.decrypt_and_hash(msg[80:])

    def message3(self) -> bytes:
        enc_s = self.ss.encrypt_and_hash(pub_of(self.s))
        self.ss.mix_key(dh(self.s, self.re))
        enc = self.ss.encrypt_and_hash(b"")
        return enc_s + enc

    def split(self) -> None:
        self.send_cs, self.recv_cs = self.ss.split()

    def encrypt(self, data: bytes) -> bytes:
        return self.send_cs.encrypt(b"", data)

    def decrypt(self, data: bytes) -> bytes:
        return self.recv_cs.decrypt(b"", data)


class NoiseXXResponder:
    """仅用于自测的对端实现。"""

    def __init__(self):
        self.ss = SymmetricState()
        self.s = X25519PrivateKey.generate()
        self.e = X25519PrivateKey.generate()
        self.re = self.rs = None

    def read_message1(self, msg: bytes) -> bytes:
        self.re = msg[:32]
        self.ss.mix_hash(self.re)
        return self.ss.decrypt_and_hash(msg[32:])

    def message2(self) -> bytes:
        e_pub = pub_of(self.e)
        self.ss.mix_hash(e_pub)
        self.ss.mix_key(dh(self.e, self.re))
        enc_s = self.ss.encrypt_and_hash(pub_of(self.s))
        self.ss.mix_key(dh(self.s, self.re))
        return e_pub + enc_s + self.ss.encrypt_and_hash(b"")

    def read_message3(self, msg: bytes) -> None:
        self.rs = self.ss.decrypt_and_hash(msg[:48])
        self.ss.mix_key(dh(self.e, self.rs))
        self.ss.decrypt_and_hash(msg[48:])

    def split(self) -> None:
        self.recv_cs, self.send_cs = self.ss.split()

    def decrypt(self, data: bytes) -> bytes:
        return self.recv_cs.decrypt(b"", data)

    def encrypt(self, data: bytes) -> bytes:
        return self.send_cs.encrypt(b"", data)


def self_test() -> int:
    ok = 0
    for round_ in range(5):
        cli, srv = NoiseXXInitiator(), NoiseXXResponder()
        m1 = cli.message1()
        assert len(m1) == 32, len(m1)
        srv.read_message1(m1)
        m2 = srv.message2()
        assert len(m2) == 96, len(m2)
        cli.read_message2(m2)
        m3 = cli.message3()
        assert len(m3) == 64, len(m3)
        srv.read_message3(m3)
        cli.split()
        srv.split()
        for payload in (b"", b"hello", os.urandom(1000), os.urandom(70000)):
            ct = cli.encrypt(payload)
            assert srv.decrypt(ct) == payload
            ct2 = srv.encrypt(payload)
            assert cli.decrypt(ct2) == payload
        ok += 1
    print(f"[noise] self-test {ok}/5 rounds ok (XX, AESGCM, SHA256, 70KB payload)")
    return 0


if __name__ == "__main__":
    import sys

    if "--self-test" in sys.argv:
        raise SystemExit(self_test())
    print(__doc__)
