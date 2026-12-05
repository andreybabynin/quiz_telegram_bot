#!/usr/bin/env python3
"""Load test: N fake participants play several rounds against a running server.

    python loadtest.py --url http://localhost:8000 --password secret --players 150 --rounds 3

WARNING: resets the quiz (all participants and answers) before and after the run.
"""

import argparse
import asyncio
import json
import random
import time
from urllib.request import Request, urlopen

import websockets


def join(base, name):
    req = Request(f"{base}/api/join", data=json.dumps({"name": name}).encode(),
                  headers={"Content-Type": "application/json"})
    return json.loads(urlopen(req, timeout=10).read())["token"]


async def recv_state(ws):
    while True:
        msg = json.loads(await ws.recv())
        if msg["type"] == "state":
            return msg


class Player:
    def __init__(self, base, ws_url, i):
        self.base, self.ws_url, self.name = base, ws_url, f"Bot {i:03d}"
        self.open_latency = []  # admin pressed "next" -> player saw the question
        self.ack_latency = []  # player answered -> server confirmed
        self.errors = 0

    async def run(self, opened_at, ready, stop):
        token = await asyncio.to_thread(join, self.base, self.name)
        async with websockets.connect(self.ws_url, max_queue=None) as ws:
            await ws.send(json.dumps({"role": "play", "token": token}))
            await recv_state(ws)
            ready.release()
            answered = set()
            while not stop.is_set():
                try:
                    s = await asyncio.wait_for(recv_state(ws), 1)
                except asyncio.TimeoutError:
                    continue
                q = s.get("question")
                if s["phase"] == "question" and q and q["id"] not in answered:
                    answered.add(q["id"])
                    self.open_latency.append(time.perf_counter() - opened_at[q["id"]])
                    await asyncio.sleep(random.uniform(0.2, 3))  # thinking
                    t0 = time.perf_counter()
                    await ws.send(json.dumps({"type": "answer", "qid": q["id"], "key": random.choice(q["options"])["key"]}))
                    while True:
                        msg = json.loads(await ws.recv())
                        if msg["type"] == "error":
                            self.errors += 1
                            break
                        if msg["type"] == "state" and msg["me"]["answer"]:
                            self.ack_latency.append(time.perf_counter() - t0)
                            break


def pct(values, p):
    return sorted(values)[min(len(values) - 1, int(len(values) * p))] * 1000 if values else float("nan")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--password", required=True)
    ap.add_argument("--players", type=int, default=150)
    ap.add_argument("--rounds", type=int, default=3)
    args = ap.parse_args()
    base = args.url.rstrip("/")
    ws_url = base.replace("http", "ws", 1) + "/ws"

    admin = await websockets.connect(ws_url, max_queue=None)
    await admin.send(json.dumps({"role": "admin", "password": args.password}))
    await admin.send(json.dumps({"type": "reset"}))
    await admin.send(json.dumps({"type": "default_time", "seconds": 0}))

    async def drain():  # admin receives every update; keep reading so its buffer never fills
        async for _ in admin:
            pass
    drain_task = asyncio.create_task(drain())

    players = [Player(base, ws_url, i) for i in range(args.players)]
    opened_at, ready, stop = {}, asyncio.Semaphore(0), asyncio.Event()
    t0 = time.perf_counter()
    tasks = [asyncio.create_task(p.run(opened_at, ready, stop)) for p in players]
    for _ in players:
        await ready.acquire()
    print(f"{args.players} players joined and connected in {time.perf_counter() - t0:.1f}s")

    for r in range(args.rounds):
        qid = None
        # read next question id from a fresh admin snapshot
        probe = await websockets.connect(ws_url)
        await probe.send(json.dumps({"role": "admin", "password": args.password}))
        qid = (await recv_state(probe))["next_id"]
        await probe.close()
        opened_at[qid] = time.perf_counter()
        await admin.send(json.dumps({"type": "next"}))
        await asyncio.sleep(4)
        await admin.send(json.dumps({"type": "close"}))
        await admin.send(json.dumps({"type": "view", "view": "leaderboard"}))
        await asyncio.sleep(1)
        print(f"round {r + 1}: {qid} done")

    stop.set()
    await asyncio.gather(*tasks)
    drain_task.cancel()
    await admin.send(json.dumps({"type": "reset"}))
    await admin.close()

    opens = [x for p in players for x in p.open_latency]
    acks = [x for p in players for x in p.ack_latency]
    errors = sum(p.errors for p in players)
    expected = args.players * args.rounds
    print(f"questions received: {len(opens)}/{expected}   answers confirmed: {len(acks)}/{expected}   errors: {errors}")
    print(f"question delivery ms: median {pct(opens, .5):.0f}  p95 {pct(opens, .95):.0f}  max {pct(opens, 1):.0f}")
    print(f"answer confirm ms:    median {pct(acks, .5):.0f}  p95 {pct(acks, .95):.0f}  max {pct(acks, 1):.0f}")
    ok = len(opens) == expected and len(acks) == expected and errors == 0
    print("OK" if ok else "PROBLEMS")


if __name__ == "__main__":
    asyncio.run(main())
