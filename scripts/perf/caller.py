"""The callers of a load step: each one asks the customer gateway for a call token, joins the LiveKit room, plays cached WAV
turns, times the first loud agent audio after each, then ends its own call. One shard = one process driving many calls on
one asyncio loop, measuring its own loop lag and CPU so a loaded generator shows in the results."""
import asyncio
import json
import os
import re
import resource
import subprocess
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

from scripts.perf.core import HANDOFF_LINES, LINES
from scripts.perf.waterfall import onsets

GATEWAY, ORIGIN = os.environ.get("SYNAPSE_GATEWAY", "http://127.0.0.1:8901"), "http://help.localhost:8901"
RATE, FRAME = 16000, 320  # 16 kHz mono, 10 ms of 16-bit samples per frame sent
LOUD = 500  # peak sample above which agent audio counts as speech
GAP, HANDOFF_GAP = 1.5, 9.0  # s of agent quiet that end a reply; a hand-off: the new agent speaks ~7 s after the old one
JOIN_S, GREET_S, REPLY_S = 20, 30, 45  # s to wait for the agent to join, the greeting, a reply
BARGE_AFTER = 1.0  # s into the agent's reply the barge-in caller starts talking


class Failed(Exception):
    def __init__(self, kind, detail=""):
        super().__init__(kind)
        self.kind, self.detail = kind, detail


def trim_tail(pcm, quiet=300):
    """16-bit LE PCM without its trailing near-silence, so 'caller stopped' is the last real sample."""
    s = memoryview(pcm[: len(pcm) // 2 * 2]).cast("h")
    end = next((i for i in range(len(s) - 1, -1, -1) if abs(s[i]) > quiet), -1) + 1
    return bytes(pcm[: end * 2])


def ensure_wavs(folder):
    """{line: trimmed PCM}; a missing WAV is made once offline with macOS `say` + ffmpeg (no stack, no model)."""
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, text in LINES.items():
        p = folder / f"{name}.wav"
        if not p.exists():
            subprocess.run(["say", "-o", str(p.with_suffix(".aiff")), text], check=True)
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(p.with_suffix(".aiff")), "-ar", str(RATE), "-ac", "1", str(p)], check=True)
            p.with_suffix(".aiff").unlink()
        with wave.open(str(p)) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, 2):
                raise SystemExit(f"{p}: need 16 kHz mono 16-bit")
            out[name] = trim_tail(w.readframes(w.getnframes()))
    return out


def loopback(url):
    """call.localhost resolves to ::1 first but LiveKit listens on IPv4 only: join via 127.0.0.1."""
    return re.sub(r"^(wss?://)[^/:]+\.localhost(?=[:/]|$)", r"\g<1>127.0.0.1", url)


def _post(path, body, hdr):
    req = urllib.request.Request(GATEWAY + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "x-synapse-customer": "1", "Origin": ORIGIN, **hdr})
    return urllib.request.urlopen(req, timeout=30)


def open_call(to_number):
    """(cookie, token, livekit url) from the gateway. 429/403 is the stack's admission limit, kept apart from other errors.
    No fallback to call-state: that would hide a gateway refusal and change the call path mid-step."""
    try:
        r = _post("/customer/session", {"to_number": to_number, "channel": "call"}, {})
        cookie = r.headers["Set-Cookie"].split(";")[0]
        d = json.load(_post("/customer/call/token", {}, {"Cookie": cookie}))
        return cookie, d["token"], loopback(d["livekit_url"])
    except urllib.error.HTTPError as e:
        raise Failed("refused_by_limit" if e.code in (403, 429) else "no_token", f"HTTP {e.code}") from None
    except (OSError, KeyError, ValueError) as e:
        raise Failed("no_token", type(e).__name__) from None


async def one_call(rtc, np, spec, to_number, pcms, t0, stop):
    """Runs one call spec; returns (call record, turns). Always ends its own call; never touches another."""
    rec = {"call": spec["call"], "t_open": None, "barge": spec["barge"], "script": spec["script"], "failure": None}
    turns, loud, state = [], [], {"agent_at": None, "gone": False}
    listeners = []  # a task nobody references can be collected mid-call
    room, cookie, connected = rtc.Room(), None, False
    quiet_for = lambda s: (time.time() - loud[-1]) > s if loud else True

    @room.on("participant_connected")
    def _joined(p):
        state["agent_at"] = state["agent_at"] or time.time()

    @room.on("participant_disconnected")
    def _left(p):
        state["gone"] = not room.remote_participants

    @room.on("disconnected")
    def _dropped(*_):
        state["gone"] = True

    @room.on("track_subscribed")
    def _track(track, pub, part):
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            async def listen():
                async for ev in rtc.AudioStream(track, sample_rate=RATE, num_channels=1, frame_size_ms=20):
                    if np.abs(np.frombuffer(ev.frame.data, np.int16)).max(initial=0) > LOUD:
                        loud.append(time.time())
            listeners.append(asyncio.ensure_future(listen()))

    async def wait(pred, limit, kind):
        end = time.time() + limit
        while not pred():
            if stop.is_set():
                raise Failed("aborted")
            if state["gone"]:
                raise Failed("dropped")
            if time.time() > end:
                raise Failed(kind) if kind else TimeoutError
            await asyncio.sleep(0.05)

    async def nap(sec):
        end = time.time() + sec
        while time.time() < end:
            if stop.is_set():
                raise Failed("aborted")
            await asyncio.sleep(min(0.1, max(0.0, end - time.time())))

    async def settle(gap, limit=60):
        try:
            await wait(lambda: loud and quiet_for(gap), limit, None)
        except TimeoutError:
            pass

    async def say(src, name):
        pcm = bytes(RATE // 2 * 2) + pcms[name]  # 0.5 s lead-in so VAD sees the start
        for i in range(0, len(pcm), FRAME):
            await src.capture_frame(rtc.AudioFrame(pcm[i:i + FRAME].ljust(FRAME, b"\0"), RATE, 1, FRAME // 2))
        await src.wait_for_playout()
        return time.time()

    try:
        await nap(t0 + spec["start"] - time.time())
        rec["t_open"] = time.time()
        cookie, token, url = await asyncio.to_thread(open_call, to_number)
        try:
            await room.connect(url, token)
        except Exception as e:  # noqa: BLE001  any refusal of the join is the failure kind, with its type
            raise Failed("join_failed", type(e).__name__) from None
        connected, t_conn = True, time.time()
        rec["connect"], rec["call_id"] = t_conn - rec["t_open"], room.name.removeprefix("call-")  # the Langfuse session id
        if room.remote_participants:
            state["agent_at"] = state["agent_at"] or t_conn
        src = rtc.AudioSource(RATE, 1)
        await room.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("caller", src),
                                                   rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        await wait(lambda: state["agent_at"], JOIN_S, "no_agent")
        rec["agent_join"] = state["agent_at"] - t_conn
        await wait(lambda: loud, GREET_S, "no_greeting")
        rec["greeting"] = loud[0] - t_conn
        await settle(GAP)
        for j, name in enumerate(spec["script"]):
            first_turn = len(turns)
            await nap(spec["think"][j])
            t_stop = await say(src, name)
            n = len(loud)
            await wait(lambda: len(loud) > n and loud[-1] > t_stop, REPLY_S, "turn_hang")
            t_first = next(x for x in loud[n:] if x > t_stop)
            turns.append({"call": spec["call"], "turn": j, "line": name, "t_stop": t_stop, "t_first": t_first})
            if spec["barge"] and j == 0:
                await nap(t_first + BARGE_AFTER - time.time())
                if quiet_for(0.3):
                    rec["barge_missed"] = "the reply ended before the barge-in"
                else:
                    t_barge = time.time()
                    t_stop = await say(src, "yesno")
                    # the agent stopped at the last loud frame before its first 0.5 s of quiet after the barge started
                    talk = [x for x in loud if x >= t_barge]
                    cut = next((a for a, b in zip(talk, talk[1:]) if b - a > 0.5), talk[-1] if talk else t_barge)
                    n = len(loud)
                    await wait(lambda: len(loud) > n and loud[-1] > t_stop, REPLY_S, "turn_hang")
                    turns.append({"call": spec["call"], "turn": j, "line": "yesno", "class": "barge_in", "t_stop": t_stop,
                                  "t_first": next(x for x in loud[n:] if x > t_stop), "barge_stop": cut - t_barge})
            await asyncio.sleep(0.5)
            await settle(HANDOFF_GAP if name in HANDOFF_LINES else GAP)
            mine = turns[first_turn:]
            for tt, nxt in zip(mine, [x["t_stop"] for x in mine[1:]] + [float("inf")], strict=True):  # each turn's loud runs, up to the next turn's stop
                tt["segments"] = onsets([x for x in loud if tt["t_stop"] < x < nxt])
    except Failed as e:
        rec["failure"], rec["detail"] = e.kind, e.detail
    except asyncio.CancelledError:
        rec["failure"] = "aborted"
        raise
    finally:
        rec["t_close"] = time.time()
        for t in listeners:
            t.cancel()
        if cookie:
            try:
                await asyncio.to_thread(_post, "/customer/end", {}, {"Cookie": cookie})
            except OSError as e:
                rec["end_error"] = type(e).__name__
        if connected:
            await room.disconnect()
    return rec, turns


async def _probe(lags, stop, period=0.05):
    """The loop's lateness: how much later than asked each short sleep woke."""
    while not stop.is_set():
        t = time.perf_counter()
        await asyncio.sleep(period)
        lags.append(time.perf_counter() - t - period)


async def _shard(idx, specs, to_number, wav_dir, t0, out, stop):
    from livekit import rtc  # imported here: the pure modules and their tests need no livekit
    import numpy as np
    pcms = ensure_wavs(Path(wav_dir))
    lags, cpu0, w0 = [], os.times(), time.time()
    probe = asyncio.create_task(_probe(lags, stop))

    async def run(spec):
        rec, turns = await one_call(rtc, np, spec, to_number, pcms, t0, stop)
        out.put(("call", rec, turns))
    await asyncio.gather(*(run(s) for s in specs))
    probe.cancel()
    cpu = os.times()
    lags.sort()
    out.put(("shard", {"shard": idx, "calls": len(specs), "lag_p99_ms": round(lags[int(0.99 * (len(lags) - 1))] * 1000, 1) if lags else None,
                       "lag_max_ms": round(lags[-1] * 1000, 1) if lags else None,
                       "cpu_pct": round(100 * ((cpu.user - cpu0.user) + (cpu.system - cpu0.system)) / max(1e-9, time.time() - w0), 1),
                       "rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1)}, None))  # macOS: bytes


def shard_main(idx, specs, to_number, wav_dir, t0, out, stop):
    """Entry of one shard process (multiprocessing target)."""
    asyncio.run(_shard(idx, specs, to_number, wav_dir, t0, out, stop))
