"""callstate-1:L17: one loop thread and one shared LiveKitAPI; room deletes run on it, bounded, and never block the end."""
import asyncio
import threading
from types import SimpleNamespace

from synapse.callstate import app as callstate


def _fake(monkeypatch, made, **rooms):
    class FakeAPI:
        def __init__(self, url, key, secret, **kw):
            made.append(self)
            self.threads = set()
            self.room = SimpleNamespace(delete_room=self._delete, update_room_metadata=self._meta)
            self.closed = False

        async def _delete(self, req):
            self.threads.add(threading.current_thread().name)
            return await rooms["delete"](req) if "delete" in rooms else None

        async def _meta(self, req):
            self.threads.add(threading.current_thread().name)

        async def aclose(self):
            self.closed = True
    monkeypatch.setattr(callstate.api, "LiveKitAPI", FakeAPI)


def test_every_action_shares_one_client_on_one_loop_thread(monkeypatch):
    made = []
    _fake(monkeypatch, made)
    d = callstate.LiveKitDispatcher("k", "s")
    try:
        d.set_room_metadata("a", "{}")
        d.delete_room("a")
        d.set_room_metadata("b", "{}")
        assert len(made) == 1 and made[0].threads == {"livekit-loop"}
        assert d.healthy()
    finally:
        d.close()
    assert made[0].closed and d.healthy()


def test_delete_later_returns_at_once_retries_and_stays_bounded(monkeypatch):
    made, tries, release = [], [], threading.Event()
    running = {"now": 0, "max": 0}

    async def delete(req):
        running["now"] += 1
        running["max"] = max(running["max"], running["now"])
        try:
            tries.append(req.room)
            if req.room == "flaky" and tries.count("flaky") < 2:
                raise RuntimeError("down")
            while not release.is_set():
                await asyncio.sleep(0.01)
        finally:
            running["now"] -= 1
    _fake(monkeypatch, made, delete=delete)
    monkeypatch.setattr(callstate, "DELETE_AT_ONCE", 2)
    d = callstate.LiveKitDispatcher("k", "s")
    try:
        for i in range(5):
            d.delete_room_later(f"r{i}", f"c{i}", sleeps=(0.01,))  # returns while the deletes still wait on `release`
        d.delete_room_later("flaky", "cf", sleeps=(0.01,))
        for _ in range(200):
            if running["max"] >= 2:
                break
            threading.Event().wait(0.01)
        assert running["max"] == 2 and running["now"] == 2
        release.set()
        for _ in range(300):
            if running["now"] == 0 and tries.count("flaky") == 2 and len(tries) == 7:
                break
            threading.Event().wait(0.01)
        assert tries.count("flaky") == 2 and running["max"] == 2
    finally:
        release.set()
        d.close()


def test_a_dead_loop_thread_fails_health(monkeypatch):
    d = callstate.LiveKitDispatcher("k", "s")
    d._loop_up()
    d._loop.call_soon_threadsafe(d._loop.stop)
    d._thread.join(timeout=4)
    assert not d.healthy()
