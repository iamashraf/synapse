"""Does the installed mlx_audio realtime STT route give early partials with the approved Whisper?

Starts mlx_audio.server on an ephemeral 127.0.0.1 port (offline, 180 s hard limit), times the batch route on one clip, then streams
the clip at real-time pace to /v1/audio/transcriptions/realtime. Run with the STT venv's python, passing this file as a path:
  <repo>/.venv-stt/bin/python scripts/bench_stt_realtime.py CLIP.wav
Downloads nothing (HF_HUB_OFFLINE=1). The server's VAD needs >= 30 ms per websocket message, so frames default to 30 ms."""
import argparse, asyncio, io, json, os, signal, socket, subprocess, sys, tempfile, time, wave
import httpx, numpy as np, websockets

MODEL = "mlx-community/whisper-large-v3-turbo-asr-fp16"
SR = 16000


def load_clip(path):
    with wave.open(path) as w:
        sr, ch, raw = w.getframerate(), w.getnchannels(), w.readframes(w.getnframes())
    x = np.frombuffer(raw, np.int16).astype(np.float32).reshape(-1, ch).mean(1)
    if sr != SR:
        x = np.interp(np.arange(int(len(x) * SR / sr)) * sr / SR, np.arange(len(x)), x)
    return x.astype(np.int16)


def wav_bytes(pcm):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR), w.writeframes(pcm.tobytes())
    return b.getvalue()


async def stream(url, pcm, frame_ms, tail_s):
    n = SR * frame_ms // 1000
    clip_s = len(pcm) / SR
    padded = np.concatenate([pcm, np.zeros(int(tail_s * SR), np.int16)])  # the server only closes an utterance on silence it sees
    events, t0 = [], None
    async with websockets.connect(url, max_size=None) as ws:
        await ws.send(json.dumps({"model": MODEL, "sample_rate": SR, "streaming": True}))
        while json.loads(await ws.recv()).get("status") != "ready":
            pass

        async def reader():
            async for m in ws:
                d = json.loads(m)
                sent = min(len(padded), (sent_frames[0]) * n) / SR
                events.append({"wall": time.monotonic() - t0, "audio": sent, "msg": d})

        sent_frames = [0]
        t0 = time.monotonic()
        rd = asyncio.create_task(reader())
        for i in range(0, len(padded) - n + 1, n):
            await ws.send(padded[i:i + n].tobytes())
            sent_frames[0] += 1
            await asyncio.sleep(max(0, t0 + sent_frames[0] * frame_ms / 1000 - time.monotonic()))
        for _ in range(100):  # up to 10 s for the final after the last frame
            if any(e["msg"].get("is_partial") is False for e in events):
                break
            await asyncio.sleep(0.1)
        await ws.send(json.dumps({"action": "stop"}))
        rd.cancel()
    return clip_s, events


def text_of(msgs):
    return "".join(m.get("delta", "") for m in msgs if m.get("type") == "delta")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("clip")
    ap.add_argument("--frame-ms", type=int, default=30)
    ap.add_argument("--tail-s", type=float, default=2.0)
    a = ap.parse_args()
    pcm = load_clip(a.clip)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    tmp = tempfile.mkdtemp(prefix="bench-stt-")
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    srv = subprocess.Popen([sys.executable, "-m", "mlx_audio.server", "--host", "127.0.0.1", "--port", str(port), "--log-dir", tmp],
                           env=env, stdout=open(os.path.join(tmp, "out.log"), "w"), stderr=subprocess.STDOUT, start_new_session=True)
    t_start = time.monotonic()
    try:
        while True:
            if srv.poll() is not None:
                sys.exit(f"server exited early (code {srv.returncode}); see {tmp}/out.log")
            if time.monotonic() - t_start > 120:
                sys.exit("server not ready in 120 s")
            try:
                if httpx.get(f"http://127.0.0.1:{port}/v1/models", timeout=2).status_code < 500:
                    break
            except httpx.HTTPError:
                time.sleep(0.5)
        batch = lambda: httpx.post(f"http://127.0.0.1:{port}/v1/audio/transcriptions", timeout=120, data={"model": MODEL, "response_format": "json"},
                                   files={"file": ("c.wav", wav_bytes(pcm), "audio/wav")})
        batch()  # warm: loads the model
        t = time.monotonic(); r = batch(); batch_s = time.monotonic() - t
        left = 180 - (time.monotonic() - t_start)
        clip_s, ev = asyncio.run(asyncio.wait_for(stream(f"ws://127.0.0.1:{port}/v1/audio/transcriptions/realtime", pcm, a.frame_ms, a.tail_s), max(left, 10)))
    finally:
        os.killpg(srv.pid, signal.SIGKILL)  # always, by PID/group
        srv.wait()
    print(f"clip {clip_s:.2f}s  batch {batch_s:.2f}s  batch text: {r.json().get('text', '').strip()!r}")
    print(f"{'wall_s':>7} {'audio_s':>8}  {'kind':<8} text")
    for e in ev:
        m = e["msg"]
        kind = m.get("type") or ("partial" if m.get("is_partial") else "final") if "text" in m or m.get("type") else str(m)[:40]
        print(f"{e['wall']:7.2f} {e['audio']:8.2f}  {kind:<8} {(m.get('delta') or m.get('text') or '')!r}")
    done = [e for e in ev if e["msg"].get("type") == "complete" or ("text" in e["msg"] and e["msg"].get("is_partial") is False)]
    part = [e for e in ev if e["msg"].get("is_partial") is True or e["msg"].get("type") == "delta"]
    fin = next((e for e in done if e["msg"].get("is_partial") is False), None)
    if not fin:
        print("no final event"); return
    ftxt = fin["msg"]["text"].strip()
    before = [e for e in ev if e["audio"] <= clip_s and e["wall"] <= fin["wall"] and e["msg"].get("type") == "delta"]
    ptxt = "".join(e["msg"]["delta"] for e in ev if e["msg"].get("type") == "delta" and e["audio"] <= clip_s and e["wall"] < fin["wall"]).strip()
    # the partial pass transcribes only the first 1.5 s; count the characters shared with the final's start
    common = len(os.path.commonprefix([ptxt, ftxt]))
    print(f"first partial at wall {part[0]['wall']:.2f}s (audio {part[0]['audio']:.2f}s)" if part else "no partial")
    print(f"final at wall {fin['wall']:.2f}s = {fin['wall'] - clip_s:+.2f}s after clip end (batch {batch_s:.2f}s)")
    print(f"partials before clip end: {len(before)} deltas; {common}/{len(ftxt)} chars of final already present")


if __name__ == "__main__":
    main()
