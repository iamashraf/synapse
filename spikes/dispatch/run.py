"""Step 0 spike: does explicit dispatch of two named workers work on the MoQ LiveKit server?

Run from the repo root with the LiveKit server (signal 9980) and STT/TTS already up:
    LIVEKIT_API_KEY=... LIVEKIT_API_SECRET=... .venv/bin/python spikes/dispatch/run.py
Raw output goes to results/spike-dispatch/. Throwaway.
"""
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import uvicorn
from livekit import api, rtc

from synapse.callstate.app import create_app

R = Path("results/spike-dispatch")
URL = "ws://127.0.0.1:9980"
KEY, SECRET = os.environ.get("LIVEKIT_API_KEY"), os.environ.get("LIVEKIT_API_SECRET")  # must match the running server
if not KEY or not SECRET:
    sys.exit("set LIVEKIT_API_KEY and LIVEKIT_API_SECRET (the values in .env) before running this spike")
ENV = {**os.environ, "LIVEKIT_URL": URL, "LIVEKIT_API_KEY": KEY, "LIVEKIT_API_SECRET": SECRET,
       "STT_URL": "http://127.0.0.1:8711/v1", "TTS_URL": "http://127.0.0.1:8712/v1",
       "CALLSTATE_URL": "http://127.0.0.1:8800"}
T0 = time.monotonic()


def log(*a):
    print(f"[{time.monotonic() - T0:6.1f}s]", *a, flush=True)


def lsof(port):
    out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout
    return out.strip().splitlines()[1:]


async def who(lk, room):
    rooms = [r.name for r in (await lk.room.list_rooms(api.ListRoomsRequest())).rooms]
    if room not in rooms:
        return f"rooms={rooms} (room absent)"
    ps = (await lk.room.list_participants(api.ListParticipantsRequest(room=room))).participants
    return "participants=" + str([(p.identity, p.kind, p.state) for p in ps])


async def watch(lk, room, secs, client=None, headers=None):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        line = await who(lk, room)
        if client:
            line += " handoff=" + str((await client.get(f"/calls/{CID}/handoff", headers=headers)).json())
        log(line)
        await asyncio.sleep(1.5)


async def main():
    global CID
    workers = []
    for name in ("front_door", "lost_card"):
        f = open(R / f"{name}.log", "w")
        p = subprocess.Popen(["perl", "-e", "alarm 280; exec @ARGV", sys.executable, "-m", f"synapse.workers.{name}", "start"],
                             env=ENV, stdout=f, stderr=subprocess.STDOUT)
        (R / f"{name}.pid").write_text(str(p.pid))
        workers.append((name, p))
        log("started worker", name, "pid", p.pid)
    try:
        for _ in range(60):
            if all("registered worker" in (R / f"{n}.log").read_text() for n, _ in workers):
                break
            await asyncio.sleep(1)
        log("workers registered:", [("registered worker" in (R / f"{n}.log").read_text()) for n, _ in workers])
        for port in (8821, 8822):
            log(f"lsof {port}:", lsof(port))
            try:
                log(f"GET :{port}/ ->", httpx.get(f"http://127.0.0.1:{port}/", timeout=3).status_code)
            except Exception as e:
                log(f"GET :{port}/ failed", repr(e))

        os.environ.update({k: ENV[k] for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")})
        os.environ["LIVEKIT_URL"] = "http://127.0.0.1:9980"  # REST goes over http
        app = create_app(audit_path=str(R / "audit.jsonl"))
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8800, log_level="warning"))
        task = asyncio.create_task(srv.serve())
        while not srv.started:
            await asyncio.sleep(0.1)

        lk = api.LiveKitAPI("http://127.0.0.1:9980", KEY, SECRET)
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8800", timeout=20) as c:
            log("Q1: POST /calls before any participant (dispatch-first)")
            r = await c.post("/calls")
            log("POST /calls ->", r.status_code, {k: v for k, v in r.json().items() if k in ("call_id", "room")} if r.is_success else r.text)
            call = r.json()
            CID, room = call["call_id"], call["room"]
            hdr = {"Authorization": f"Bearer {app.state.calls[CID]['worker_token']}"}
            log("dispatches:", [(d.agent_name, d.room) for d in (await lk.agent_dispatch.list_dispatch(room_name=room))])
            await watch(lk, room, 8)  # nobody joined yet

            log("caller joins")
            caller = rtc.Room()
            await caller.connect(URL, call["token"])
            log("caller connected, remote participants:", [p.identity for p in caller.remote_participants.values()])
            await watch(lk, room, 25)

            log("Q2: handoff to lost_card")
            r = await c.post(f"/calls/{CID}/handoff", json={"to": "lost_card"}, headers=hdr)
            log("POST handoff ->", r.status_code, r.text)
            t0 = time.monotonic()
            while time.monotonic() - t0 < 14:
                st = (await c.get(f"/calls/{CID}/handoff", headers=hdr)).json()["status"]
                if st == "joined":
                    break
                await asyncio.sleep(0.5)
            log("handoff status", st, f"after {time.monotonic() - t0:.1f}s (service flips to failed at 10 s)")
            await watch(lk, room, 15, c, hdr)
            await caller.disconnect()
        await lk.aclose()
        srv.should_exit = True
        await task
    finally:
        for _, p in workers:
            p.terminate()


asyncio.run(main())
