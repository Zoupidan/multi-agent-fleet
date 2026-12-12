#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Muse 协议层登录态抽取器。

从本机 Electron/Chromium profile 直接读取 muse.ai 的 cookie 并解密
（Windows DPAPI + AES-256-GCM），产出可被协议层直接加载的 cookie jar。

不截图、不驱动页面、不注入脚本。只读 profile 文件。

用法：
  python tools/muse_cookies.py profiles
  python tools/muse_cookies.py hosts   --profile <name>
  python tools/muse_cookies.py extract --host muse.ai --out state/auth/muse.cookies.json
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

APPDATA = Path(os.environ.get("APPDATA", ""))
ROOTS = [
    APPDATA / "Antigravity",
    APPDATA / "Antigravity IDE",
    APPDATA / "Code",
    APPDATA / "Cursor",
    APPDATA / "Google" / "Chrome",
    APPDATA / "Microsoft" / "Edge",
]


# ---------------------------------------------------------------- DPAPI
class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_unprotect(data: bytes) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def local_state_key(root: Path) -> bytes:
    ls = root / "Local State"
    obj = json.loads(ls.read_text(encoding="utf-8"))
    enc = base64.b64decode(obj["os_crypt"]["encrypted_key"])
    if not enc.startswith(b"DPAPI"):
        raise ValueError(f"unexpected encrypted_key prefix: {enc[:8]!r}")
    return dpapi_unprotect(enc[5:])


# ---------------------------------------------------------------- AES-GCM
def aes_gcm_decrypt(key: bytes, nonce: bytes, ct_tag: bytes) -> bytes:
    """AES-256-GCM，返回明文（去掉 16 字节 tag）。"""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        return AESGCM(key).decrypt(nonce, ct_tag, None)
    except ImportError:
        pass
    try:
        from Crypto.Cipher import AES  # type: ignore

        ct, tag = ct_tag[:-16], ct_tag[-16:]
        return AES.new(key, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ct, tag)
    except ImportError as exc:  # noqa: BLE001
        raise RuntimeError(
            "需要 cryptography 或 pycryptodome 才能解密 Chromium v10 cookie: "
            "pip install cryptography"
        ) from exc


def decrypt_value(enc: bytes, key: bytes, host_key: str) -> tuple[str, str]:
    """返回 (明文, 版本)。"""
    if not enc:
        return "", "empty"
    if enc[:3] in (b"v10", b"v11"):
        pt = aes_gcm_decrypt(key, enc[3:15], enc[15:])
        # Chrome >= M24: 明文前 32 字节 = SHA256(host_key)
        if len(pt) >= 32 and pt[:32] == _sha256(host_key.encode()):
            pt = pt[32:]
        return pt.decode("utf-8", "replace"), enc[:3].decode()
    if enc[:3] == b"v20":
        raise RuntimeError("v20 app-bound cookie（需要 Chrome 的 app-bound 服务，跳过）")
    # 老式 DPAPI 直加密
    return dpapi_unprotect(enc).decode("utf-8", "replace"), "dpapi"


def _sha256(b: bytes) -> bytes:
    import hashlib

    return hashlib.sha256(b).digest()


# ---------------------------------------------------------------- profile 扫描
def cookie_dbs(root: Path) -> list[Path]:
    out = []
    for pat in ("Network/Cookies", "Cookies", "Partitions/*/Network/Cookies",
                "Default/Network/Cookies", "Profile */Network/Cookies"):
        out.extend(sorted(root.glob(pat)))
    return [p for p in out if p.is_file()]


def profiles() -> list[dict]:
    rows = []
    for root in ROOTS:
        if not (root / "Local State").exists():
            continue
        for db in cookie_dbs(root):
            rows.append({
                "name": str(db.parent.parent.relative_to(root)).replace("\\", "/") or ".",
                "root": str(root),
                "db": str(db),
                "mtime": db.stat().st_mtime,
                "size": db.stat().st_size,
            })
    rows.sort(key=lambda r: r["mtime"], reverse=True)
    return rows


def _copy_locked(src: Path, dst: Path) -> None:
    """复制被浏览器独占打开的文件（CreateFileW + 全共享 + BACKUP_SEMANTICS）。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    GENERIC_READ = 0x80000000
    FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000

    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                               wintypes.HANDLE]
    h = k32.CreateFileW(str(src), GENERIC_READ, FILE_SHARE_ALL, None, OPEN_EXISTING,
                        FILE_FLAG_BACKUP_SEMANTICS, None)
    if h == wintypes.HANDLE(-1).value or h is None:
        err = ctypes.get_last_error()
        raise OSError(err, f"CreateFileW failed on {src}")

    buf = ctypes.create_string_buffer(1 << 20)
    read = wintypes.DWORD()
    try:
        with open(dst, "wb") as out:
            while True:
                if not k32.ReadFile(h, buf, len(buf), ctypes.byref(read), None):
                    raise OSError(ctypes.get_last_error(), f"ReadFile failed on {src}")
                if read.value == 0:
                    break
                out.write(buf.raw[: read.value])
    finally:
        k32.CloseHandle(h)


def open_db_readonly(db: Path) -> sqlite3.Connection:
    tmp = Path(tempfile.gettempdir()) / f"muse_ck_{os.getpid()}_{db.parent.name}.db"
    try:
        shutil.copy2(db, tmp)
    except PermissionError:
        _copy_locked(db, tmp)
    for suffix in ("-wal", "-shm"):
        side = Path(str(db) + suffix)
        if side.exists():
            shutil.copy2(side, Path(str(tmp) + suffix))
    return sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)


def hosts(db: Path, limit: int = 40) -> list[tuple]:
    con = open_db_readonly(db)
    try:
        return con.execute(
            "select host_key, count(*), max(last_access_utc) from cookies "
            "group by host_key order by 2 desc limit ?", (limit,)
        ).fetchall()
    finally:
        con.close()


def extract(db: Path, key: bytes, host_filter: str) -> list[dict]:
    con = open_db_readonly(db)
    try:
        cur = con.execute(
            "select host_key,name,path,expires_utc,is_secure,is_httponly,"
            "value,encrypted_value from cookies where host_key like ?",
            (f"%{host_filter}%",),
        )
        out, skipped = [], []
        for host, name, path, exp, sec, http, value, enc in cur.fetchall():
            try:
                plain, ver = decrypt_value(enc or b"", key, host)
            except Exception as exc:  # noqa: BLE001
                skipped.append({"host": host, "name": name, "error": str(exc)})
                continue
            if not plain:
                plain = value or ""
            out.append({
                "domain": host,
                "name": name,
                "path": path or "/",
                "secure": bool(sec),
                "httpOnly": bool(http),
                # Chromium 时间：1601-01-01 起的微秒
                "expires": (exp / 1_000_000 - 11644473600) if exp else 0,
                "value": plain,
                "enc": ver,
            })
        return out, skipped
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("profiles")

    p_hosts = sub.add_parser("hosts")
    p_hosts.add_argument("--profile", required=False, default="hub-browser-anonymous")

    p_ex = sub.add_parser("extract")
    p_ex.add_argument("--profile", default="hub-browser-anonymous")
    p_ex.add_argument("--db", help="直接指定 cookie sqlite 文件（配合 locked_read 拷贝产物）")
    p_ex.add_argument("--root", help="user-data-dir（读 Local State 用）；默认取 Antigravity 根")
    p_ex.add_argument("--host", default="muse")
    p_ex.add_argument("--out", required=True)

    args = ap.parse_args(argv)

    if args.cmd == "profiles":
        for r in profiles():
            print(f"{r['name']:<45} {r['size']:>8}  {r['db']}")
        return 0

    plist = profiles()
    if args.cmd == "hosts":
        hits = [r for r in plist if args.profile in r["name"]]
        if not hits:
            print(f"no profile matching {args.profile!r}", file=sys.stderr)
            return 2
        for r in hits:
            print(f"== {r['name']}  {r['db']}")
            for h in hosts(Path(r["db"])):
                print(f"   {h[0]:<45} {h[1]:>4}  {h[2]}")
        return 0

    # extract
    if args.db:
        hits = [{"name": "explicit", "root": args.root or str(APPDATA / "Antigravity"),
                 "db": args.db}]
    else:
        hits = [r for r in plist if args.profile in r["name"]]
    if not hits:
        print(f"no profile matching {args.profile!r}", file=sys.stderr)
        return 2
    total, allskipped = [], []
    for r in hits:
        root = Path(r["root"])
        try:
            key = local_state_key(root)
        except Exception as exc:  # noqa: BLE001
            print(f"[!] {r['name']}: local state key 失败: {exc}", file=sys.stderr)
            continue
        got, skipped = extract(Path(r["db"]), key, args.host)
        for g in got:
            g["profile"] = r["name"]
        total.extend(got)
        allskipped.extend(skipped)
        print(f"[+] {r['name']}: {len(got)} cookies", file=sys.stderr)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"host_filter": args.host, "cookies": total,
                               "skipped": allskipped}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"[+] wrote {len(total)} cookies -> {out}", file=sys.stderr)
    for c in total:
        v = c["value"]
        print(f"    {c['domain']:<22} {c['name']:<28} {len(v):>4} chars  {c['enc']}")
    if allskipped:
        print(f"[!] skipped {len(allskipped)}", file=sys.stderr)
        for s in allskipped[:5]:
            print(f"    {s}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
