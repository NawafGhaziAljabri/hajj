"""Smoke test: connect to the stream, validate frames, print a rate summary.

    python tools/peek.py [--url ws://localhost:8080/ws/positions] [--seconds 20] [--token T]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time

import websockets

FIELDS = {"bId", "st", "dt", "lt", "ln", "sp", "ang"}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://localhost:8080/ws/positions")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--token")
    ap.add_argument("--show", type=int, default=3, help="records to print")
    a = ap.parse_args()
    url = a.url + (f"?token={a.token}" if a.token else "")
    frames = records = bad = 0
    buses: set[int] = set()
    t0 = time.time()
    async with websockets.connect(url) as ws:
        while time.time() - t0 < a.seconds:
            frame = json.loads(await ws.recv())
            frames += 1
            for key, rec in frame.get("positions", {}).items():
                records += 1
                buses.add(rec.get("bId"))
                ok = set(rec) == FIELDS and key == str(rec["bId"]) and all(rec[f] is not None for f in FIELDS)
                ok = ok and -90 <= rec["lt"] <= 90 and -180 <= rec["ln"] <= 180 and rec["lt"] != 0
                bad += not ok
                if a.show > 0:
                    print(json.dumps(rec, ensure_ascii=False))
                    a.show -= 1
    secs = time.time() - t0
    print(f"{frames} frames ({frames / secs:.1f}/s), {records} records ({records / secs:.0f}/s), "
          f"{len(buses)} buses, {bad} records failing basic checks (expected >0 only when faults are on)")


if __name__ == "__main__":
    asyncio.run(main())
