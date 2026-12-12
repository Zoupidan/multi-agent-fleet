import asyncio, json, sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from muse_proto import Gateway, MuseAuth

async def main():
    g = Gateway(MuseAuth())
    await g.connect()
    try:
        r = await g.request("daemon", "GET", "/chat/history", timeout=60)
        d = json.loads(r["body"])
        evs = (d.get("result") or {}).get("chat_events") or []
        for e in evs[-6:]:
            print(f'{e.get("occurred_at_ms")} {e.get("event_name"):22} '
                  f'{(e.get("display_text") or "")[:200]!r}')
    finally:
        await g.close()

asyncio.run(main())
