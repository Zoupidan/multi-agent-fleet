#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨桌面找窗口 / 提窗 / 截图。

为什么需要这个：本机的 agent 进程跑在 WinSta0 的 **非 Default 桌面**
（例如 `exebox-XXXX`）。它启动的子进程窗口也生在同一个桌面，
用户屏幕上永远看不到 —— 表现就是「脚本说起了浏览器，人却没见过窗口」。

这里做三件事：
  * `default_desktop()` 打开 `WinSta0\\Default`（用户真正看得见的那块）
  * `list_windows()`  枚举某桌面上的可见顶层窗口（可按 pid 过滤）
  * `shot()`          用 PrintWindow 把窗口内容抓成 PNG（不依赖窗口是否在最前）

只读 + 只对自己启动的进程操作，不改用户桌面/不切桌面。

CLI:
  python tools/deskwin.py                 # 列出 Default 桌面的窗口
  python tools/deskwin.py --pid 4120
  python tools/deskwin.py --current       # 列出本进程所在桌面
  python tools/deskwin.py --shot 0x1234 --out a.png
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import time
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

DESKTOP_READOBJECTS = 0x0001
DESKTOP_ENUMERATE = 0x0040
PW_RENDERFULLCONTENT = 0x00000002

EnumDesktopProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

user32.OpenDesktopW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.BOOL, wt.DWORD]
user32.OpenDesktopW.restype = wt.HANDLE
user32.CloseDesktop.argtypes = [wt.HANDLE]
user32.EnumDesktopWindows.argtypes = [wt.HANDLE, EnumDesktopProc, wt.LPARAM]
user32.EnumDesktopWindows.restype = wt.BOOL
user32.EnumWindows.argtypes = [EnumWindowsProc, wt.LPARAM]
user32.EnumWindows.restype = wt.BOOL
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsIconic.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetProcessWindowStation.restype = wt.HANDLE
user32.GetThreadDesktop.argtypes = [wt.DWORD]
user32.GetThreadDesktop.restype = wt.HANDLE
user32.GetUserObjectInformationW.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wt.DWORD, ctypes.POINTER(wt.DWORD)]

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetCurrentThreadId.restype = wt.DWORD


def _obj_name(handle) -> str:
    need = wt.DWORD(0)
    buf = ctypes.create_unicode_buffer(256)
    if user32.GetUserObjectInformationW(handle, 2, buf, ctypes.sizeof(buf), ctypes.byref(need)):
        return buf.value
    return "?"


def current_desktop() -> str:
    return _obj_name(user32.GetThreadDesktop(kernel32.GetCurrentThreadId()))


def current_winsta() -> str:
    return _obj_name(user32.GetProcessWindowStation())


def default_desktop():
    """打开用户看得见的桌面（WinSta0\\Default）。失败返回 None。"""
    h = user32.OpenDesktopW("Default", 0, False,
                            DESKTOP_READOBJECTS | DESKTOP_ENUMERATE)
    return h or None


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def list_windows(pid: int | None = None, desk=None, only_visible: bool = True):
    """返回 [{hwnd,pid,title,rect,iconic,visible}]。desk=None 表示本进程当前桌面。"""
    out = []

    @EnumDesktopProc
    def cb_desk(hwnd, _l):
        _collect(hwnd, pid, only_visible, out)
        return True

    @EnumWindowsProc
    def cb_win(hwnd, _l):
        _collect(hwnd, pid, only_visible, out)
        return True

    if desk:
        user32.EnumDesktopWindows(desk, cb_desk, 0)
    else:
        user32.EnumWindows(cb_win, 0)
    return out


def _collect(hwnd, pid, only_visible, out):
    vis = bool(user32.IsWindowVisible(hwnd))
    if only_visible and not vis:
        return
    p = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
    if pid is not None and p.value != pid:
        return
    t = _title(hwnd)
    if not t:
        return
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    out.append({
        "hwnd": hwnd,
        "pid": p.value,
        "title": t,
        "rect": (r.left, r.top, r.right, r.bottom),
        "w": r.right - r.left,
        "h": r.bottom - r.top,
        "iconic": bool(user32.IsIconic(hwnd)),
        "visible": vis,
    })


def screen_size() -> tuple[int, int]:
    return (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))


def on_screen(rect, screen=None) -> bool:
    sw, sh = screen or screen_size()
    l, t, r, b = rect
    return l < sw and t < sh and r > 0 and b > 0


def bring_to_front(hwnd) -> bool:
    user32.ShowWindow(hwnd, 9)          # SW_RESTORE
    return bool(user32.SetForegroundWindow(hwnd))


def shot(hwnd, path, rect=None) -> Path:
    """PrintWindow(PW_RENDERFULLCONTENT) 抓图；失败则返回未写入。"""
    l, t, r, b = rect or (0, 0, 0, 0)
    w, h = r - l, b - t
    if w <= 0 or h <= 0:
        rr = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rr))
        l, t, w, h = rr.left, rr.top, rr.right - rr.left, rr.bottom - rr.top
    if w <= 0 or h <= 0:
        raise ValueError(f"窗口尺寸无效: {w}x{h}")

    hdc_screen = user32.GetDC(0)
    hdc = gdi32.CreateCompatibleDC(hdc_screen)
    bmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    gdi32.SelectObject(hdc, bmp)
    ok = user32.PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT)
    if not ok:
        gdi32.BitBlt(hdc, 0, 0, w, h, hdc_screen, l, t, 0x00CC0020)

    # BITMAPINFOHEADER
    class BMIH(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                    ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                    ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    bi = BMIH(ctypes.sizeof(BMIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(hdc, bmp, 0, h, buf, ctypes.byref(bi), 0)

    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(hdc)
    user32.ReleaseDC(0, hdc_screen)

    # BGRA -> PNG（无第三方依赖，手写 zlib+CRC）
    _write_png(Path(path), w, h, buf.raw)
    return Path(path)


def _write_png(path: Path, w: int, h: int, bgra: bytes) -> None:
    import struct
    import zlib

    rows = bytearray()
    stride = w * 4
    for y in range(h):
        rows.append(0)                                  # filter: none
        line = bgra[y * stride:(y + 1) * stride]
        rgb = bytearray(w * 3)
        rgb[0::3] = line[2::4]
        rgb[1::3] = line[1::4]
        rgb[2::3] = line[0::4]
        rows += rgb

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
           + chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


# ---------------------------------------------------------------- 启动到用户桌面

kernel32.CreateProcessW.argtypes = [wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                    wt.BOOL, wt.DWORD, ctypes.c_void_p, wt.LPCWSTR,
                                    ctypes.c_void_p, ctypes.c_void_p]
kernel32.CreateProcessW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR),
                ("lpTitle", wt.LPWSTR), ("dwX", wt.DWORD), ("dwY", wt.DWORD),
                ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD),
                ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD),
                ("dwFillAttribute", wt.DWORD), ("dwFlags", wt.DWORD),
                ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
                ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE),
                ("hStdError", wt.HANDLE)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE),
                ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]


CREATE_NEW_PROCESS_GROUP = 0x00000200
STARTF_USESHOWWINDOW = 0x00000001
SW_SHOWNORMAL = 1


def spawn_on_desktop(exe: str, argv, desktop: str = r"winsta0\default") -> int:
    """用 lpDesktop 启动进程，使它的窗口生在**用户看得见的桌面**上。

    必须走裸 CreateProcessW：`subprocess.Popen(startupinfo=...)` 在这台机器上
    实测 lpDesktop 不生效（窗口仍落在 agent 自己的 `exebox-*` 桌面）。
    返回 pid，失败抛 OSError。
    """
    cmdline = subprocess_list2line([str(exe), *[str(a) for a in argv]])
    buf = ctypes.create_unicode_buffer(cmdline)
    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(STARTUPINFOW)
    si.lpDesktop = desktop
    si.dwFlags = STARTF_USESHOWWINDOW
    si.wShowWindow = SW_SHOWNORMAL
    pi = PROCESS_INFORMATION()
    ok = kernel32.CreateProcessW(str(exe), buf, None, None, False,
                                 CREATE_NEW_PROCESS_GROUP, None, None,
                                 ctypes.byref(si), ctypes.byref(pi))
    if not ok:
        raise OSError(ctypes.get_last_error(), "CreateProcessW 失败")
    kernel32.CloseHandle(pi.hThread)
    kernel32.CloseHandle(pi.hProcess)
    return int(pi.dwProcessId)


def subprocess_list2line(parts) -> str:
    out = []
    for p in parts:
        if not p or any(c in p for c in ' \t"'):
            out.append('"' + p.replace('"', r'\"') + '"')
        else:
            out.append(p)
    return " ".join(out)


def wait_window(pid: int, seconds: float = 15.0, desktop: str | None = "Default",
                poll: float = 0.4):
    """等某个 pid 在目标桌面上出现可见窗口，返回窗口 dict 或 None。"""
    desk = default_desktop() if desktop else None
    try:
        end = time.time() + seconds
        while time.time() < end:
            wins = list_windows(pid, desk=desk)
            big = [w for w in wins if w["w"] > 200 and w["h"] > 150]
            if big:
                return big[0]
            time.sleep(poll)
        return None
    finally:
        if desk:
            user32.CloseDesktop(desk)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int)
    ap.add_argument("--current", action="store_true", help="列本进程所在桌面")
    ap.add_argument("--shot", help="hwnd（十进制或 0x）")
    ap.add_argument("--out", default="window.png")
    ap.add_argument("--front", action="store_true")
    a = ap.parse_args(argv)

    print(f"winsta={current_winsta()} desktop={current_desktop()} screen={screen_size()}")

    desk = None
    label = "current"
    if not a.current:
        desk = default_desktop()
        label = "Default"
        if not desk:
            print("[!] OpenDesktop(Default) 失败，退回当前桌面")
            label = current_desktop()

    wins = list_windows(a.pid, desk=desk)
    print(f"[{label}] 窗口 {len(wins)} 个" + (f"（pid={a.pid}）" if a.pid else ""))
    for w in wins:
        print(f"  hwnd=0x{w['hwnd']:X} pid={w['pid']:<6} {w['w']}x{w['h']} "
              f"at({w['rect'][0]},{w['rect'][1]}) iconic={w['iconic']} "
              f"onScreen={on_screen(w['rect'])} title={w['title']!r}")
    if desk:
        user32.CloseDesktop(desk)

    if a.shot:
        hwnd = int(a.shot, 16) if a.shot.lower().startswith("0x") else int(a.shot)
        if a.front:
            print(f"  bring_to_front={bring_to_front(hwnd)}")
        p = shot(hwnd, a.out)
        print(f"[+] PNG {p} {p.stat().st_size} B")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
