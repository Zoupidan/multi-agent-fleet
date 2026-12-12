#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""设置写入路径验证（幂等写入，不改变实际策略）：

  1. PATCH /permissions/settings  connector_default/network_default = 现值
  2. POST  /model                 selected_model = 现值
  3. 回读确认，并打印 generation 变化

用法：python tools/probe_write.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from muse_proto import Gateway, MuseAuth  # noqa: E402


async def get(g, path, timeout=60):
    r = await g.request("sentinel" if path.startswith("/permissions") else "daemon",
                        "GET", path, timeout=timeout)
    return r.get("status"), json.loads(r["body"]).get("result", {})


async def main() -> int:
    g = Gateway(MuseAuth())
    await g.connect()
    try:
        st, settings = await get(g, "/permissions/settings")
        print("settings before:", {k: settings.get(k) for k in
                                   ("connector_default", "network_default",
                                    "tproxy_mode", "mitm_mode", "sni_rejection_mode")})

        body = json.dumps({
            "connector_default": settings.get("connector_default", "auto_allow"),
            "network_default": settings.get("network_default", "auto_allow"),
        }).encode()
        r = await g.request("sentinel", "PATCH", "/permissions/settings", body=body, timeout=60)
        print("PATCH /permissions/settings ->", r.get("status"),
              r.get("body", b"")[:300].decode("utf-8", "replace"))

        st, after = await get(g, "/permissions/settings")
        print("settings after :", {k: after.get(k) for k in
                                   ("connector_default", "network_default",
                                    "tproxy_mode", "mitm_mode", "sni_rejection_mode")})

        st, model = await get(g, "/model")
        print("model before:", {k: model.get(k) for k in ("selected_model", "generation")})
        r = await g.request("daemon", "POST", "/model",
                            body=json.dumps({"model": model.get("selected_model", "auto/auto")}).encode(),
                            timeout=60)
        print("POST /model ->", r.get("status"),
              r.get("body", b"")[:300].decode("utf-8", "replace"))
        st, model2 = await get(g, "/model")
        print("model after :", {k: model2.get(k) for k in ("selected_model", "generation")})
        return 0
    finally:
        await g.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
