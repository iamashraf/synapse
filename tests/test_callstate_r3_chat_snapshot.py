"""callstate-2:M3: the chat stream reads a snapshot between its lazy-expiry reads, so a poll does not write every 0.5 s."""
import asyncio
from types import SimpleNamespace

from synapse.callstate import chat_routes


def test_polls_between_the_expiry_reads_use_the_snapshot(monkeypatch):
    monkeypatch.setattr(chat_routes, "POLL_S", 0.01)
    monkeypatch.setattr(chat_routes, "EXPIRE_S", 0.1)
    reads = {"fresh": 0, "snapshot": 0}
    call = {"id": "c", "state": "live", "transcript": [], "channel": "chat"}

    def fresh(cid):
        reads["fresh"] += 1
        return call

    def snapshot(cid):
        reads["snapshot"] += 1
        return call
    store = SimpleNamespace(live_rows=lambda cid: [], lock=__import__("threading").RLock())
    ctx = SimpleNamespace(fresh=fresh, snapshot=snapshot, store=store, clock=lambda: 0.0, voice_status=None, person_state=None)
    monkeypatch.setattr(chat_routes, "live", lambda c, cid, secrets: {"partials": [], "speaking": {}})

    async def go():
        async def consume():
            async for _ in chat_routes._frames(ctx, "c", -1, set(), {}, asyncio.Event()):
                pass
        task = asyncio.create_task(consume())
        while reads["fresh"] + reads["snapshot"] < 30:
            await asyncio.sleep(0.01)
        task.cancel()
    asyncio.run(asyncio.wait_for(go(), 20))
    assert reads["snapshot"] > reads["fresh"] >= 1
