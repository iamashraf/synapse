#!/usr/bin/env python3
"""Simulated caller: join a voice call on a line, publish WAV(s), record the agent's audio, end the call.

uv run --with livekit e2e/demo/wav_caller.py LINE OUTDIR WAV [WAV ...] [--to-number +15550100001, LINE then is -]
Ends after the first agent reply that follows the last WAV (one LLM turn), or after --max seconds.
Writes OUTDIR/agent.wav (16 kHz mono) and OUTDIR/result.json. A voice call has no customer SSE (409); read the transcript from the console."""
import argparse, asyncio, contextlib, fcntl, json, math, os, re, sys, time, urllib.error, urllib.request, uuid, wave
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import spend_gate as sg
from spend_gate import APPROVED_CAP_USD, call_est, cap_usd, env_usd, gate, ledger_total, reservation

BASE, ORIGIN, CS = "http://127.0.0.1:8901", "http://help.localhost:8901", "http://127.0.0.1:8800"
RATE = 16000
LEDGER = sg.LEDGER


def self_check():
    import tempfile
    ok = {"DEMO_LLM_OK": "1"}
    gate(True, ok, 0, 1, 0.0, 0.01, 20.0)
    for bad in [(False, ok, 0, 1, 0), (True, {}, 0, 1, 0), (True, ok, 1, 1, 0), (True, ok, 0, 6, 0), (True, ok, 0, 1, 19.995)]:
        try: gate(*bad, 0.01, 20.0)
        except SystemExit: continue
        raise AssertionError(bad)
    for k, v in [("DEMO_SPEND_CAP_USD", x) for x in ("nan", "inf", "-1", "0", "", "abc", "21")] + [("DEMO_CALL_EST_USD", x) for x in ("nan", "inf", "-1", "0", "abc")]:
        try: (cap_usd if "CAP" in k else call_est)({k: v})
        except SystemExit: continue
        raise AssertionError((k, v))
    d = Path(tempfile.mkdtemp()); p = d / "l.md"
    for init, setup in [(False, None), (False, "garbage\n"), (False, "Total x ~$nan est. of $20.\n")]:
        if setup: p.write_text(setup)
        try:
            with reservation("x", True, ok, path=p, init=init): raise AssertionError("ran")
        except SystemExit: pass
    p.unlink(); sg.CALLS_MADE = 0
    with reservation("x", True, ok, path=p, init=True) as i:
        assert "reserved" in p.read_text(); i["settle"] = "call t"  # booked before the call
    assert "call t" in p.read_text() and abs(ledger_total(p.read_text()) - 0.01) < 1e-9
    try:
        with reservation("x", True, ok, path=p): raise AssertionError("2nd call")
    except SystemExit: pass
    print("gate self-check ok")


def selector(line, to_number):
    """The create-call body's addressing: a line key, or a dialed placeholder number (E.164-shaped) that call-state resolves."""
    if to_number is None:
        return {"line": line}
    if not re.fullmatch(r"\+[1-9][0-9]{6,14}", to_number):
        sys.exit("refused: --to-number must look like +15550100001")
    return {"to_number": to_number}


def loopback(url):
    """call.localhost resolves to ::1 first but LiveKit listens on IPv4 only: join via 127.0.0.1 (a bare *.localhost host only)."""
    return re.sub(r"^(wss?://)[^/:]+\.localhost(?=[:/]|$)", r"\g<1>127.0.0.1", url)


def label(line, to_number):
    return line if to_number is None else "dialed"  # the number is never written to result.json


class Call:
    """One call: via the caller page gateway (:8901) when it can create calls, else straight to call-state (:8800)."""
    def __init__(self, line, reserved, to_number=None):
        if not isinstance(reserved, sg.Reserved):  # the gate runs wherever the call is placed, not only in main
            raise RuntimeError("Call needs a spend_gate reservation: refusing an ungated call")
        self.hdr = {"x-synapse-customer": "1", "Content-Type": "application/json"}
        try:
            r = self._do(BASE, "POST", "/customer/session", {**selector(line, to_number), "channel": "call"}, {**self.hdr, "Origin": ORIGIN})
            self.hdr["Cookie"] = r.headers["Set-Cookie"].split(";")[0]; self.hdr["Origin"] = ORIGIN
            self.base, self.via, self.call_id = BASE, "gateway", None
            d = json.load(self._do(BASE, "POST", "/customer/call/token", {}, self.hdr))
            self.token, self.lk, self.ev, self.end_path = d["token"], loopback(d["livekit_url"]), "/customer/events", "/customer/end"
        except urllib.error.HTTPError as e:  # the running call-state may not allow the page origin; same call, same agent
            r = json.load(self._do(CS, "POST", "/calls", {**selector(line, to_number), "channel": "voice"}, {"Origin": CS}))
            self.hdr = {"X-Keypad-Token": r["keypad_token"], "Content-Type": "application/json"}
            self.base, self.via = CS, f"callstate (gateway {e.code})"
            self.token, self.lk = r["token"], loopback(r["livekit"]["ws_url"])
            self.ev, self.end_path = f"/calls/{r['call_id']}/chat/stream", f"/calls/{r['call_id']}/end"
            self.call_id = r["call_id"]

    def _do(self, base, method, path, body, hdr):
        h = {"Content-Type": "application/json", **hdr}
        return urllib.request.urlopen(urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                                             method=method, headers=h), timeout=30)

    def open(self, method, path, body=None):
        return self._do(self.base, method, path, body, self.hdr)


def read_wav(p):
    with wave.open(p) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (RATE, 1, 2), f"{p}: need 16 kHz mono 16-bit"
        return w.readframes(w.getnframes())


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("line", nargs="?"); ap.add_argument("outdir", nargs="?"); ap.add_argument("wavs", nargs="*")
    ap.add_argument("--live", action="store_true", help="required (with env DEMO_LLM_OK=1): this makes a real LLM voice call")
    ap.add_argument("--max-calls", type=int, default=1, help="calls allowed per invocation, 1..5 (this script places one call per run)")
    ap.add_argument("--init-ledger", action="store_true", help="create a missing spend ledger (very first run only, with the owner's say)")
    ap.add_argument("--to-number", help="address the line by a dialed placeholder number (+15550100001) instead of its key; pass LINE as -")
    ap.add_argument("--self-check", action="store_true")
    ap.add_argument("--max", type=float, default=60, help="seconds to wait for the agent reply")
    ap.add_argument("--gap", type=float, default=1.5, help="seconds of agent silence that count as the reply being finished (raise when lines synthesise slowly)")
    a = ap.parse_args()
    if a.self_check:
        return self_check()
    if not (a.line and a.outdir and a.wavs):
        ap.error("LINE OUTDIR WAV [WAV ...] required")
    for n, v in (("--max", a.max), ("--gap", a.gap)):
        if not (math.isfinite(v) and v >= 0):
            sys.exit(f"refused: {n} must be a finite number >= 0")
    selector(a.line, a.to_number)  # a bad number is refused before the gate books anything
    from livekit import rtc  # imported late so --self-check and the offline tests need no livekit
    with reservation(a.line, a.live, os.environ, a.max_calls, LEDGER, a.init_ledger) as settle:
        await run_call(a, settle, rtc)


async def run_call(a, settle, rtc):
    out = Path(a.outdir); out.mkdir(parents=True, exist_ok=True)
    call = Call(a.line, settle, a.to_number)

    room = rtc.Room()
    agent_pcm, state = bytearray(), {"last_loud": 0.0, "heard": False, "sent_done": 0.0, "greeted": False}

    @room.on("track_subscribed")
    def _(track, pub, part):
        if track.kind != rtc.TrackKind.KIND_AUDIO:
            return
        async def rec():
            async for ev in rtc.AudioStream(track, sample_rate=RATE, num_channels=1):
                d = bytes(ev.frame.data); agent_pcm.extend(d)
                peak = max(memoryview(d).cast("h"), default=0, key=abs)
                if abs(peak) > 500:
                    state["last_loud"] = time.time()
                    if state["sent_done"]:  # only count a reply after our last WAV finished
                        state["heard"] = True
                    else:
                        state["greeted"] = True
        asyncio.ensure_future(rec())

    await room.connect(call.lk, call.token)
    src = rtc.AudioSource(RATE, 1)
    await room.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("caller", src),
                                               rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
    t0 = time.time()
    while time.time() - t0 < 25:  # let the agent greeting finish: heard, then ~1 s of silence (or 25 s cap)
        await asyncio.sleep(0.25)
        if state["greeted"] and time.time() - state["last_loud"] > 1.0:
            break
    for w in a.wavs:
        pcm = bytes(RATE * 3) + read_wav(w)  # 1.5 s leading silence so VAD does not clip the first word
        for i in range(0, len(pcm), 320):  # 10 ms frames
            chunk = pcm[i:i + 320].ljust(320, b"\0")
            await src.capture_frame(rtc.AudioFrame(chunk, RATE, 1, 160))
        await src.wait_for_playout()
        await asyncio.sleep(0.5)
    state["sent_done"] = time.time()
    while time.time() - state["sent_done"] < a.max:
        await asyncio.sleep(0.25)
        if state["heard"] and time.time() - state["last_loud"] > a.gap:
            break
    end = call.open("POST", call.end_path, {}).status
    await room.disconnect()
    with wave.open(str(out / "agent.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(bytes(agent_pcm))
    res = {"greeted": state["greeted"], "line": label(a.line, a.to_number), "wavs": a.wavs, "agent_heard": state["heard"], "agent_seconds": round(len(agent_pcm) / 2 / RATE, 1),
           "end_status": end, "via": call.via, "call_id": call.call_id, "elapsed": round(time.time() - t0, 1)}
    (out / "result.json").write_text(json.dumps(res, indent=1)); print(res)
    settle["settle"] = f"call {call.call_id}"

if __name__ == "__main__":
    asyncio.run(main())
