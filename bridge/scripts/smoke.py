"""Smoke-test a running bridge the way the glasses app talks to it.

  python scripts/smoke.py                      # list sessions, open latest (read-only)
  python scripts/smoke.py --open <session_id>
  python scripts/smoke.py --new --send "reply with just: pong" --wait 60

Reads BRIDGE_TOKEN from the environment (source ../.env first).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time

import websockets


def short(s: str, n: int = 90) -> str:
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("BRIDGE_URL", "ws://127.0.0.1:9135"))
    ap.add_argument("--open", default="latest")
    ap.add_argument("--new", action="store_true")
    ap.add_argument("--send")
    ap.add_argument("--wait", type=float, default=3)
    a = ap.parse_args()

    async with websockets.connect(f"{a.url}/g2?token={os.environ['BRIDGE_TOKEN']}") as ws:
        async def req(msg: dict, until: set[str], timeout: float = 60) -> dict:
            await ws.send(json.dumps(msg))
            end = time.monotonic() + timeout
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), end - time.monotonic()))
                if m["t"] in until:
                    return m
                print("  <<", short(json.dumps(m)))

        print("hello:", await ws.recv())
        s = await req({"op": "list"}, {"sessions", "error"})
        for it in s.get("items", [])[:8]:
            print(f"  {it['source']:<11} {short(it['title'], 50):<50} {it['id']}")
        m = await req({"op": "new"} if a.new else {"op": "open", "session_id": a.open}, {"session", "error"}, 200)
        if m["t"] == "error":
            print("open error:", m)
            return
        print(f"\nopened {m['id']} '{m['title']}' running={m['running']} approvals={len(m['approvals'])}")
        for msg in m["messages"][-4:]:
            print(f"  {msg['role']:>9}: {short(msg['text'])}")
        if a.send:
            await ws.send(json.dumps({"op": "send", "text": a.send}))
        end = time.monotonic() + a.wait
        while time.monotonic() < end:
            try:
                ev = json.loads(await asyncio.wait_for(ws.recv(), end - time.monotonic()))
            except asyncio.TimeoutError:
                break
            print("  ev", short(json.dumps(ev), 160))


if __name__ == "__main__":
    asyncio.run(main())
