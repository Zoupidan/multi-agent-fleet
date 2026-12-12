#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""前提依赖自检：一条命令证明"跑协议层需要的东西都在"。

  python tools/doctor.py            # 只查本地依赖与登录态
  python tools/doctor.py --live     # 再加一次真实 WSS 握手 + /identity

检查项：Python 版本 / 依赖模块 / cookie 文件 / gateway 引导 / Noise 自测 /
        token 端点 / vm 唤醒 / WSS 升级 / identity。
退出码 0 = 全绿。
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

REQUIRED = ["cryptography", "websockets"]
OPTIONAL = ["Crypto", "nacl", "requests", "httpx"]

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"[{'OK ' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def local_checks() -> None:
    check("python >= 3.10", sys.version_info >= (3, 10), sys.version.split()[0])
    for mod in REQUIRED:
        try:
            m = importlib.import_module(mod)
            check(f"module {mod}", True, getattr(m, "__version__", "installed"))
        except Exception as exc:  # noqa: BLE001
            check(f"module {mod}", False, f"{type(exc).__name__}: {exc}")
    for mod in OPTIONAL:
        try:
            importlib.import_module(mod)
            check(f"optional {mod}", True)
        except Exception:
            check(f"optional {mod}", False, "missing (仅备用后端)")

    cookie = ROOT.parent / "state/auth/muse.cookies.json"
    if cookie.exists():
        data = json.loads(cookie.read_text(encoding="utf-8"))
        names = {c["name"] for c in data.get("cookies", [])}
        check("cookie 文件", True, f"{len(names)} cookies, hatch_sess={'hatch_sess' in names}")
    else:
        check("cookie 文件", False, str(cookie))

    check("方法目录", (ROOT.parent / "state/methods.json").exists(),
          str(ROOT.parent / "state/methods.json"))

    from noise_xx import self_test  # noqa: E402
    try:
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            self_test()
        check("Noise 自测", True, buf.getvalue().strip()[:60])
    except Exception as exc:  # noqa: BLE001
        check("Noise 自测", False, f"{type(exc).__name__}: {exc}")


async def live_checks() -> None:
    from muse_proto import Gateway, MuseAuth, _http  # noqa: E402

    auth = MuseAuth()
    try:
        gw = auth.bootstrap(force=True)
        check("网关引导", bool(gw.get("authToken")), gw.get("vmName", "")[:8])
    except Exception as exc:  # noqa: BLE001
        check("网关引导", False, f"{type(exc).__name__}: {exc}")
        return

    status, _raw, _ = _http("POST", "/api/hatch/vm/wake", auth.jar,
                            {"vm_id": gw["vmName"], "retry_count": 0})
    check("vm/wake", status == 200, f"HTTP {status}")

    g = None
    try:
        g = Gateway(auth)
        await g.connect()
        check("WSS + Noise 握手", True, "split ok")
        r = await g.request("daemon", "GET", "/identity", timeout=30)
        check("/identity", r.get("status") == 200, f"HTTP {r.get('status')}")
    except Exception as exc:  # noqa: BLE001
        check("WSS + Noise 握手", False, f"{type(exc).__name__}: {str(exc)[:120]}")
    finally:
        if g:
            await g.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    args = ap.parse_args(argv)

    print("== 本地依赖")
    local_checks()
    if args.live:
        print("\n== 线上链路")
        asyncio.run(live_checks())

    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} ok")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
