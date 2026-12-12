"""callstate-4:M4: one tick lists its rooms together (bounded), and a failed listing costs only its own call."""
import asyncio
from types import SimpleNamespace

from synapse.callstate import watcher


def _call(i):
    return {"id": f"c{i}", "room": f"r{i}", "state": "live", "agent_seen": True, "caller_seen": True, "dispatches": 1}


def test_rooms_are_listed_together_up_to_the_bound_and_a_failure_is_one_calls_own(monkeypatch):
    monkeypatch.setattr(watcher, "LISTS_AT_ONCE", 3)
    running, peak, checked, errors = {"n": 0}, {"n": 0}, [], []

    class Lister:
        async def list(self, room):
            running["n"] += 1
            peak["n"] = max(peak["n"], running["n"])
            await asyncio.sleep(0.02)
            running["n"] -= 1
            if room == "r1":
                raise RuntimeError("boom")
            return []
    calls = {f"c{i}": _call(i) for i in range(6)}
    state = SimpleNamespace(lock=__import__("threading").RLock(), calls=calls)
    w = watcher.AgentWatcher(state, Lister(), lambda cid, seen: True, lambda cid, why: None, on_error=lambda cid, t: errors.append((cid, t)))

    async def check(call, s, parts):
        checked.append(call["id"])
    monkeypatch.setattr(w, "_check", check)
    asyncio.run(w.tick())
    assert peak["n"] == 3 and checked == ["c0", "c2", "c3", "c4", "c5"] and errors == [("c1", "RuntimeError")]
