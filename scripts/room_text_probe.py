"""Joins a live call's room as a hidden listener and counts any text the room carries (lk.transcription, lk.chat, the legacy
transcription event). Exit 0 when none arrived, 1 otherwise. Prints counts only, never the text or the token.

    .venv/bin/python scripts/room_text_probe.py <call_id> [--seconds 60]

The URL is wss://call.localhost:9980 when STACK_MTLS=1, else ws://127.0.0.1:9980; --url overrides it.
Place a call first and speak (say some digits); the probe reads LIVEKIT_API_KEY from .env and the secret from .secrets/livekit/api_secret.
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path

from livekit import rtc
from synapse import livekit_grants as g

ROOT = Path(__file__).resolve().parent.parent


async def main(call_id, seconds, url):
    env = dict(l.split("=", 1) for l in (ROOT / ".env").read_text().splitlines() if "=" in l)
    secret = (ROOT / ".secrets/livekit/api_secret").read_text().removesuffix("\n")
    token = g.monitor_tokens(env["LIVEKIT_API_KEY"], secret, call_id, "probe", 0, "listen")[f"call-{call_id}"]
    got = {"lk.transcription": 0, "lk.chat": 0, "transcription_received": 0}
    room = rtc.Room()

    def on_stream(topic):
        def handler(reader, _identity):
            got[topic] += 1
        return handler

    for topic in ("lk.transcription", "lk.chat"):
        room.register_text_stream_handler(topic, on_stream(topic))
    room.on("transcription_received", lambda *_: got.__setitem__("transcription_received", got["transcription_received"] + 1))
    await room.connect(url, token)
    await asyncio.sleep(seconds)
    await room.disconnect()
    print(" ".join(f"{k}={v}" for k, v in got.items()))
    return 1 if any(got.values()) else 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument("call_id")
    p.add_argument("--seconds", type=int, default=60)
    # the mTLS stack serves the room over TLS only (no client certificate on that listener); the system keychain trusts the CA (tutorial 03)
    p.add_argument("--url", default="wss://call.localhost:9980" if os.environ.get("STACK_MTLS") == "1" else "ws://127.0.0.1:9980")
    a = p.parse_args()
    sys.exit(asyncio.run(main(a.call_id, a.seconds, a.url)))
