"""Live spike for the supervisor monitor grants (not run in tests; for integration-qa).

Run, with a LiveKit server on loopback and the keys in env vars (never passed as args, never printed):
    LK_KEY=... LK_SECRET=... python scripts/monitor_spike.py --url ws://127.0.0.1:7880 --key-env LK_KEY --secret-env LK_SECRET
Hard stop after 120 s. Prints only "PASS|FAIL|INFO <check>: <detail>" lines, no tokens or sids.
 1 hidden listen joins; the caller does not see it in remote_participants     (PASS = hidden works)
 2 hidden monitor publish attempt                                              (INFO allowed|refused: the open fact)
 3 whisper: caller never gets the aside track, the human agent does           (PASS = aside room isolates)
 4 barge: the caller receives the monitor's track                              (PASS)
 5 participant_connected for the hidden monitor reaches a non-hidden client    (INFO yes|no: the open fact)
 6 the room survives the AI worker leaving while the caller stays             (PASS)
A FAIL on 1, 3, 4 or 6 blocks the design; 2 and 5 only decide how the console words things.
"""
import argparse
import asyncio
import ipaddress
import os
import signal
import sys
import uuid
from datetime import timedelta
from urllib.parse import urlparse

from synapse import livekit_grants as g


def loopback(url):
    host = urlparse(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="monitor grant spike against a loopback LiveKit server", allow_abbrev=False)
    p.add_argument("--url", required=True)
    p.add_argument("--key-env", required=True)
    p.add_argument("--secret-env", required=True)
    a = p.parse_args(argv)
    if not loopback(a.url):
        p.error("--url must be a loopback host")
    return a


def out(status, name, detail=""):
    print(f"{status} {name}" + (f": {detail}" if detail else ""), flush=True)


async def main(a):
    from livekit import api, rtc
    key, secret = os.environ[a.key_env], os.environ[a.secret_env]
    cid = uuid.uuid4().hex[:12]
    room_name, aside = f"call-{cid}", f"call-{cid}-aside"

    def tok(identity, room, publish=True):
        gr = api.VideoGrants(room_join=True, room=room, can_subscribe=True, can_publish=publish,
                             can_publish_sources=["microphone"] if publish else [], can_publish_data=False)
        return api.AccessToken(key, secret).with_identity(identity).with_ttl(timedelta(seconds=60)).with_grants(gr).to_jwt()

    async def join(token):
        r = rtc.Room()
        await r.connect(a.url, token)
        return r

    async def publish(r):
        src = rtc.AudioSource(48000, 1)
        t = rtc.LocalAudioTrack.create_audio_track("mic", src)
        await r.local_participant.publish_track(t, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))

    def watch(r):
        got = []
        r.on("track_subscribed", lambda t, pub, p: got.append(p.identity))
        return got

    rooms = []

    async def step(name, coro):
        try:
            await coro
        except Exception as e:  # a failed check must not stop the others
            out("FAIL", name, type(e).__name__)

    async def c1():
        caller = await join(tok(f"caller-{cid}", room_name)); rooms.append(caller)
        seen = []
        caller.on("participant_connected", lambda p: seen.append(p.identity))
        mon = await join(g.monitor_tokens(key, secret, cid, "spike", 0, "listen")[room_name]); rooms.append(mon)
        await asyncio.sleep(1)
        out("PASS" if not any(p.identity.startswith("monitor-") for p in caller.remote_participants.values())
            else "FAIL", "1 hidden monitor invisible to caller")
        out("INFO", "5 participant_connected for hidden monitor reached a non-hidden client",
            "yes" if any(i.startswith("monitor-") for i in seen) else "no")
        try:
            await publish(mon)
            await asyncio.sleep(1)
            out("INFO", "2 hidden monitor publish", "allowed" if mon.local_participant.track_publications else "refused")
        except Exception as e:
            out("INFO", "2 hidden monitor publish", f"refused ({type(e).__name__})")

    async def c3():
        r, a_room = f"{room_name}-w", f"{room_name}-w-aside"
        caller = await join(tok(f"caller-{cid}w", r)); rooms.append(caller)
        agent = await join(g.agent_token(key, secret, f"{cid}-w", "spike")); rooms.append(agent)
        agent_aside = await join(tok(g.AGENT_PREFIX + "spike", a_room, publish=False)); rooms.append(agent_aside)
        caller_got, agent_got = watch(caller), watch(agent_aside)
        toks = g.monitor_tokens(key, secret, f"{cid}-w", "spike", 1, "whisper")
        mon_aside = await join(toks[a_room]); rooms.append(mon_aside)
        await publish(mon_aside)
        await asyncio.sleep(2)
        out("PASS" if not caller_got and agent_got else "FAIL", "3 whisper isolated to human agent")

    async def c4():
        r = f"{room_name}-b"
        caller = await join(tok(f"caller-{cid}b", r)); rooms.append(caller)
        got = watch(caller)
        mon = await join(g.monitor_tokens(key, secret, f"{cid}-b", "spike", 2, "barge")[r]); rooms.append(mon)
        await publish(mon)
        await asyncio.sleep(2)
        out("PASS" if got else "FAIL", "4 barge heard by caller")

    async def c6():
        r = f"{room_name}-s"
        caller = await join(tok(f"caller-{cid}s", r)); rooms.append(caller)
        worker = await join(tok(f"agent-ai-{cid}", r)); rooms.append(worker)
        await asyncio.sleep(1)
        await worker.disconnect()
        await asyncio.sleep(2)
        out("PASS" if caller.isconnected() else "FAIL", "6 room survives AI worker leaving")

    try:
        for name, c in (("1", c1), ("3", c3), ("4", c4), ("6", c6)):
            await step(name, c())
    finally:
        for r in rooms:
            try:
                await r.disconnect()
            except Exception:  # noqa: BLE001 one failed disconnect must not leave the rest connected
                pass  # one failed disconnect must not leave the rest connected


if __name__ == "__main__":
    args = parse_args()
    signal.alarm(120)
    asyncio.run(main(args))
    sys.exit(0)
