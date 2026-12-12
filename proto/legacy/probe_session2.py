import asyncio, json, sys
sys.path.insert(0, r"D:\Box\muse jiabrake\tools")
from muse_proto import Gateway, MuseAuth


async def try_call(g, label, method, params, service="daemon"):
    body = json.dumps({"method": method, "params": params}).encode()
    r = await g.request(service, "POST", method, body=body, timeout=40)
    print(f"{label:38} -> {r.get('status')} {r.get('body', b'')[:220].decode('utf-8','replace')}")
    return r


async def main():
    g = Gateway(MuseAuth())
    await g.connect()
    try:
        variants = [
            ("origin=web", {"title": "new hire", "origin": "web", "lifecycle": "persistent"}),
            ("origin=main", {"title": "new hire", "origin": "main", "lifecycle": "standard"}),
            ("origin=chat", {"title": "new hire", "origin": "chat", "lifecycle": "active"}),
            ("no title", {"origin": "web", "lifecycle": "persistent"}),
        ]
        for label, params in variants:
            await try_call(g, "session.start " + label, "/api/session/start", params)
        r = await g.request("daemon", "POST", "/chat/stream",
                            body=json.dumps({"message": "hi", "new_session": True}).encode(),
                            timeout=30)
        print("chat.stream new_session ->", r.get("status"),
              r.get("body", b"")[:200].decode("utf-8", "replace"))
    finally:
        await g.close()

asyncio.run(main())
