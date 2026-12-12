#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取被其它进程独占打开的文件（同用户、同会话）。

原理：Chromium 的 cookie SQLite 以拒绝共享的方式打开，普通 open/Copy-Item 会
ERROR_SHARING_VIOLATION。这里枚举目标进程的句柄表，把指向该文件的句柄
DuplicateHandle 进本进程，然后 ReadFile —— 不打补丁、不提权、不注入。

用法：
  python tools/locked_read.py <source-path> <dest-path>
  python tools/locked_read.py --list-pids <source-path>
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import sys
from pathlib import Path

ntdll = ctypes.WinDLL("ntdll")
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.DuplicateHandle.restype = wintypes.BOOL
k32.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
                                ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                                wintypes.BOOL, wintypes.DWORD]
k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
k32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR,
                                          wintypes.DWORD, wintypes.DWORD]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.GetFileType.restype = wintypes.DWORD
k32.GetFileType.argtypes = [wintypes.HANDLE]

SystemExtendedHandleInformation = 64
STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
PROCESS_DUP_HANDLE = 0x0040
DUPLICATE_SAME_ACCESS = 0x00000002


class SYSTEM_HANDLE_TABLE_ENTRY_INFO_EX(ctypes.Structure):
    _fields_ = [
        ("Object", ctypes.c_void_p),
        ("UniqueProcessId", ctypes.c_void_p),
        ("HandleValue", ctypes.c_void_p),
        ("GrantedAccess", wintypes.ULONG),
        ("CreatorBackTraceIndex", wintypes.USHORT),
        ("ObjectTypeIndex", wintypes.USHORT),
        ("HandleAttributes", wintypes.ULONG),
        ("Reserved", wintypes.ULONG),
    ]


def _iter_handles():
    size = 1 << 20
    buf = ctypes.create_string_buffer(size)
    ret_len = wintypes.ULONG()
    while True:
        status = ntdll.NtQuerySystemInformation(
            SystemExtendedHandleInformation, buf, size, ctypes.byref(ret_len)
        ) & 0xFFFFFFFF
        if status == STATUS_INFO_LENGTH_MISMATCH:
            size = max(size * 2, ret_len.value + (1 << 16))
            buf = ctypes.create_string_buffer(size)
            continue
        if status != 0:
            raise OSError(f"NtQuerySystemInformation failed: 0x{status & 0xFFFFFFFF:08X}")
        break
    count = ctypes.cast(buf, ctypes.POINTER(ctypes.c_size_t))[0]
    # SYSTEM_HANDLE_INFORMATION_EX = { ULONG_PTR NumberOfHandles; ULONG_PTR Reserved; entries[]; }
    arr = ctypes.cast(
        ctypes.byref(buf, 2 * ctypes.sizeof(ctypes.c_size_t)),
        ctypes.POINTER(SYSTEM_HANDLE_TABLE_ENTRY_INFO_EX),
    )
    for i in range(count):
        yield arr[i]


def _norm(p: str) -> str:
    p = p.replace("\\\\?\\", "").replace("\\??\\", "")
    return os.path.normcase(os.path.abspath(p))


def _open_proc(pid: int):
    h = k32.OpenProcess(PROCESS_DUP_HANDLE, False, pid)
    return h or None


def find_handles(target: Path, only_pids: set[int] | None = None,
                 quiet: bool = False) -> list[tuple[int, int]]:
    """返回 [(pid, handle_value)]。"""
    want = _norm(str(target))
    out = []
    procs: dict[int, int] = {}
    cur = k32.GetCurrentProcess()
    seen = 0
    for e in _iter_handles():
        pid = int(e.UniqueProcessId or 0)
        if pid == 0 or pid == os.getpid():
            continue
        if only_pids and pid not in only_pids:
            continue
        seen += 1
        if pid not in procs:
            procs[pid] = _open_proc(pid) or 0
        hp = procs[pid]
        if not hp:
            continue
        dup = wintypes.HANDLE()
        ok = k32.DuplicateHandle(
            wintypes.HANDLE(hp), wintypes.HANDLE(e.HandleValue), wintypes.HANDLE(cur),
            ctypes.byref(dup), 0, False, DUPLICATE_SAME_ACCESS
        )
        if not ok:
            continue
        try:
            # 只对磁盘文件取路径；管道/事件等类型会阻塞或报错
            if k32.GetFileType(dup) != 1:  # FILE_TYPE_DISK
                continue
            buf = ctypes.create_unicode_buffer(1024)
            n = k32.GetFinalPathNameByHandleW(dup, buf, 1024, 0)
            if n and _norm(buf.value) == want:
                out.append((pid, int(e.HandleValue)))
        finally:
            k32.CloseHandle(dup)
    for hp in procs.values():
        if hp:
            k32.CloseHandle(wintypes.HANDLE(hp))
    if not quiet:
        print(f"[locked_read] scanned {seen} handles across {len(procs)} pids",
              file=sys.stderr)
    return out


def copy_via_handle(pid: int, handle_value: int, dest: Path) -> int:
    hp = _open_proc(pid)
    if not hp:
        raise OSError(ctypes.get_last_error(), f"OpenProcess({pid}) failed")
    dup = wintypes.HANDLE()
    try:
        ok = k32.DuplicateHandle(
            wintypes.HANDLE(hp), wintypes.HANDLE(handle_value), k32.GetCurrentProcess(),
            ctypes.byref(dup), 0, False, DUPLICATE_SAME_ACCESS
        )
        if not ok:
            raise OSError(ctypes.get_last_error(), "DuplicateHandle failed")
        k32.SetFilePointerEx(dup, ctypes.c_longlong(0), None, 0)
        buf = ctypes.create_string_buffer(1 << 20)
        read = wintypes.DWORD()
        total = 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as fh:
            while True:
                if not k32.ReadFile(dup, buf, len(buf), ctypes.byref(read), None):
                    raise OSError(ctypes.get_last_error(), "ReadFile failed")
                if read.value == 0:
                    break
                fh.write(buf.raw[: read.value])
                total += read.value
        return total
    finally:
        if dup:
            k32.CloseHandle(dup)
        k32.CloseHandle(wintypes.HANDLE(hp))


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("dest", nargs="?")
    ap.add_argument("--list-pids", action="store_true")
    ap.add_argument("--pid", help="逗号分隔的 pid 白名单")
    a = ap.parse_args(argv)
    src = Path(a.source)
    pids = {int(x) for x in a.pid.split(",")} if a.pid else None
    hits = find_handles(src, pids)
    if a.list_pids or not a.dest:
        for pid, hv in hits:
            print(f"pid={pid} handle=0x{hv:X}")
        return 0 if hits else 3
    if not hits:
        print(f"no handle found for {src}", file=sys.stderr)
        return 3
    pid, hv = hits[0]
    n = copy_via_handle(pid, hv, Path(a.dest))
    print(f"copied {n} bytes from pid={pid} handle=0x{hv:X} -> {a.dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
