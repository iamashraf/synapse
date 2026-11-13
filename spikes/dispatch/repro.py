"""Reproduce dropped front_door dispatches shortly after workers start. Throwaway.

From the repo root (STT 8711 and TTS 8712 up):  .venv/bin/python spikes/dispatch/repro.py [out_dir]
Starts the MoQ LiveKit server, the real call-state service and both workers, then POSTs /calls every 2 s for
40 s from the moment the workers register. A call counts as joined if an agent participant appears within 15 s.
Raw output goes to out_dir (default results/repro). Every child has its own alarm.
"""
import asyncio
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx
import uvicorn
from livekit import api

from synapse.callstate.app import create_app

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "results/repro")
OUT.mkdir(parents=True, exist_ok=True)
SERVER = Path.home() / "github_space/livekit-quic-spikes/moq/bin/livekit-server"
KEY, SECRET = "API" + secrets.token_hex(8), secrets.token_hex(32)
ENV = {**os.environ, "LIVEKIT_API_KEY": KEY, "LIVEKIT_API_SECRET": SECRET,
       "STT_URL": "http://127.0.0.1:8711/v1", "TTS_URL": "http://127.0.0.1:8712/v1",
       "CALLSTATE_URL": "http://127.0.0.1:8800", "PYTHONPATH": os.getcwd()}
T0 = time.monotonic()
kids = []


def log(*a):
    print(f"[{time.monotonic() - T0:6.1f}s]", *a, flush=True)


def start(name, args, env):
    f = open(OUT / f"{name}.log", "w")
    p = subprocess.Popen(["perl", "-e", "alarm 300; exec @ARGV", *args], env=env, stdout=f, stderr=subprocess.STDOUT)
    (OUT / f"{name}.pid").write_text(str(p.pid))
    kids.append(p)
    log("started", name, "pid", p.pid)


async def agent_joined(lk, room, secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        try:
            ps = (await lk.room.list_participants(api.ListParticipantsRequest(room=room))).participants
            if any(p.kind == 4 for p in ps):  # 4 = AGENT
                return time.monotonic()
        except Exception:
            pass
        await asyncio.sleep(0.5)
    return None


async def one(lk, c, i, t_start, results):
    t_post = time.monotonic()
    r = await c.post("/calls")
    room = r.json()["room"]
    t = await agent_joined(lk, room, 15)
    results.append((i, room, t_post - t_start, None if t is None else t - t_post))
    log(f"call {i} {room} posted at +{t_post - t_start:.1f}s ->", "JOINED %.1fs" % (t - t_post) if t else "NO AGENT in 15s")
    await lk.room.delete_room(api.DeleteRoomRequest(room=room))  # frees the agent so calls do not pile up


async def main():
    (OUT / "livekit.yaml").write_text(f"""port: 9980
rtc:
  udp_port: 9982-9983
  tcp_port: 0
  enable_loopback_candidate: true
  interfaces:
    includes: [lo0]
  ips:
    includes: [127.0.0.1/32]
webtransport:
  port: 9990
  allowed_origins: [http://127.0.0.1:8800]
debug_handler:
  port: 8160
prometheus:
  port: 8889
logging:
  level: debug
keys:
  {KEY}: {SECRET}
""")
    start("livekit", [str(SERVER), "--dev", "--bind", "127.0.0.1", "--node-ip", "127.0.0.1", "--config", str(OUT / "livekit.yaml")], ENV)
    await asyncio.sleep(3)
    wenv = {**ENV, "LIVEKIT_URL": "ws://127.0.0.1:9980"}
    for n in ("front_door", "lost_card"):
        start(n, [sys.executable, "-m", f"synapse.workers.{n}", "start"], wenv)
    os.environ.update(LIVEKIT_URL="http://127.0.0.1:9980")
    app = create_app(audit_path=str(OUT / "audit.jsonl"))
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8800, log_level="warning"))
    task = asyncio.create_task(srv.serve())
    try:
        for _ in range(90):
            if all("registered worker" in (OUT / f"{n}.log").read_text() for n in ("front_door", "lost_card")):
                break
            await asyncio.sleep(0.5)
        log("workers registered; placing calls every 2 s for 40 s")
        lk = api.LiveKitAPI("http://127.0.0.1:9980", KEY, SECRET)
        results, tasks, t_start = [], [], time.monotonic()
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8800", timeout=20) as c:
            for i in range(20):
                tasks.append(asyncio.create_task(one(lk, c, i, t_start, results)))
                await asyncio.sleep(2)
            await asyncio.gather(*tasks)
        await lk.aclose()
        drops = [r for r in results if r[3] is None]
        log(f"RESULT calls={len(results)} dropped={len(drops)} dropped_at={[round(r[2], 1) for r in drops]}")
    finally:
        srv.should_exit = True
        await task
        for p in kids:
            p.terminate()


asyncio.run(main())
