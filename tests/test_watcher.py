import asyncio
import json
import threading

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app, dispatch_with_retry
from synapse.callstate.watcher import AgentWatcher, Participant
from test_callstate_store import action, client, to_lost_card, verify, worker

ORIGIN = "http://127.0.0.1:8800"


class FlakyDispatcher:
    def __init__(self, fail=0):
        self.fail, self.attempts, self.calls = fail, 0, []

    def dispatch(self, agent_name, room, metadata):
        self.attempts += 1
        self.calls.append((agent_name, room, metadata))
        if self.attempts <= self.fail:
            raise RuntimeError("down")


class FakeLister:
    def __init__(self):
        self.rooms, self.error = {}, None

    def set(self, cid, agent=True, caller=True):
        parts = ([Participant(f"caller-{cid}", False)] if caller else []) + ([Participant("agent-1", True)] if agent else [])
        self.rooms[f"call-{cid}"] = parts

    async def list(self, room):
        if self.error:
            raise self.error
        return list(self.rooms.get(room, []))


SID = "PA_first"  # the sid the shared test helpers report


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class Rig:
    def __init__(self, tmp_path, fail=0, dispatcher=None, **kw):
        self.d = dispatcher or FlakyDispatcher(fail)
        self.lister, self.clock, self.sleeps = FakeLister(), Clock(), []
        self.app = create_app(dispatcher=self.d, audit_path=str(tmp_path / "audit.jsonl"), state_db=str(tmp_path / "state.db"),
                              lister=self.lister, watch=False, clock=self.clock, dispatch_sleep=self.sleeps.append, **kw)
        self.audit = tmp_path / "audit.jsonl"
        self.c = client(self.app)
        self.call = self.c.post("/calls").json()
        self.cid = self.call["call_id"]
        self.call["worker_token"] = self.app.state.calls[self.cid]["worker_token"]
        self.app.state.calls[self.cid]["caller_sid"] = SID  # the caller has joined: state reads need a sid call-state holds

    def tick(self, at=None):
        if at is not None:
            self.clock.t = 1000.0 + at
        asyncio.run(self.app.state.watcher.tick())

    def rows(self):
        return [json.loads(x) for x in self.audit.read_text().splitlines()]

    def last(self):
        r = self.rows()[-1]
        return (r["action"], r["outcome"], r["reason"])

    def state_status(self, token):
        return self.c.get(f"/calls/{self.cid}/state", headers={"Authorization": f"Bearer {token}", "X-Caller-Sid": SID}).status_code

    def meta(self, i=-1):
        return json.loads(self.d.calls[i][2])

    def ended(self):
        return self.app.state.calls[self.cid]["state"] == "ended"


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


# --- dispatch retry ---

def test_dispatch_retries_then_succeeds():
    d, sleeps = FlakyDispatcher(fail=2), []
    dispatch_with_retry(d, "agent", "r", "{}", sleep=sleeps.append)
    assert d.attempts == 3 and sleeps == [0.3, 0.9]


def test_dispatch_raises_the_last_error_after_three_attempts():
    d = FlakyDispatcher(fail=99)
    with pytest.raises(RuntimeError):
        dispatch_with_retry(d, "agent", "r", "{}", sleep=lambda s: None)
    assert d.attempts == 3


def test_dispatch_failure_after_retries_is_502(tmp_path):
    d = FlakyDispatcher(fail=99)
    app = create_app(dispatcher=d, audit_path=str(tmp_path / "a.jsonl"), state_db=str(tmp_path / "s.db"), watch=False,
                     dispatch_sleep=lambda s: None)
    assert client(app).post("/calls").status_code == 502 and app.state.calls == {} and d.attempts == 3


def test_first_dispatch_metadata_has_resume_false(rig):
    assert rig.meta(0) == {"call_id": rig.cid, "worker_token": rig.call["worker_token"], "resume": False, "channel": "voice"}


def test_each_attempt_gets_a_fresh_token_and_only_the_returning_one_is_stored(tmp_path):
    r = Rig(tmp_path, fail=1)  # the first attempt "timed out" after maybe creating the dispatch
    first, second = r.meta(0)["worker_token"], r.meta(1)["worker_token"]
    assert first != second and r.sleeps == [0.3]
    assert r.state_status(first) == 403 and r.state_status(second) == 200
    assert r.app.state.calls[r.cid]["worker_token"] == second


# --- watcher ticks ---

def test_agent_present_means_no_action(rig):
    rig.lister.set(rig.cid)
    for i in range(10):
        rig.tick(i * 6)
    assert len(rig.d.calls) == 1 and not rig.ended()


def test_agent_gone_redispatches_with_resume(rig):
    old = rig.call["worker_token"]
    rig.lister.set(rig.cid); rig.tick(0)
    rig.lister.set(rig.cid, agent=False); rig.tick(1)
    rig.tick(4.9)  # 3.9 s after the first absent tick
    assert len(rig.d.calls) == 1
    rig.tick(5.1)
    assert len(rig.d.calls) == 2
    meta = rig.meta()
    assert meta["resume"] is True and meta["call_id"] == rig.cid and meta["worker_token"] != old
    assert rig.state_status(old) == 403 and rig.state_status(meta["worker_token"]) == 200
    assert rig.last() == ("redispatch", "allowed", "2")


def test_agent_never_joined_redispatches_without_resume(rig):
    rig.lister.set(rig.cid, agent=False); rig.tick(0)
    rig.tick(9.9); assert len(rig.d.calls) == 1
    rig.tick(10.1); assert len(rig.d.calls) == 2 and rig.meta()["resume"] is False


def test_redispatch_limit_ends_call(rig):
    rig.lister.set(rig.cid, agent=False)
    t = 0
    for _ in range(4):
        rig.tick(t); t += 10.1; rig.tick(t); t += 0.1
    assert len(rig.d.calls) == 3 and rig.ended()  # the first dispatch and two redispatches
    assert rig.last() == ("end", "allowed", "no agent")


def test_caller_gone_ends_call_without_redispatch(rig):
    rig.lister.set(rig.cid); rig.tick(0)
    rig.lister.set(rig.cid, agent=True, caller=False); rig.tick(1)
    rig.tick(15.0); assert not rig.ended()  # 14 s
    rig.tick(16.1); assert rig.ended()
    assert rig.last() == ("end", "allowed", "caller left") and len(rig.d.calls) == 1


def test_caller_slow_to_join_is_left_alone(rig):
    rig.lister.set(rig.cid, agent=True, caller=False)
    for t in range(0, 600, 20):
        rig.tick(t)
    assert not rig.ended() and len(rig.d.calls) == 1
    rig.lister.set(rig.cid, agent=False, caller=False)
    for t in range(600, 700, 20):
        rig.tick(t)
    assert not rig.ended() and len(rig.d.calls) == 1


def test_blip_shorter_than_grace_does_nothing(rig):
    rig.lister.set(rig.cid); rig.tick(0)
    rig.lister.set(rig.cid, agent=False); rig.tick(1); rig.tick(4)
    rig.lister.set(rig.cid); rig.tick(4.5)
    rig.lister.set(rig.cid, agent=False); rig.tick(5); rig.tick(8)
    assert len(rig.d.calls) == 1


def test_listing_error_takes_no_action(rig):
    rig.lister.set(rig.cid); rig.tick(0)
    rig.lister.error = RuntimeError("livekit down")
    for t in range(1, 61, 5):
        rig.tick(t)
    assert len(rig.d.calls) == 1 and not rig.ended()


def test_ended_call_is_ignored(rig):
    rig.c.post(f"/calls/{rig.cid}/end", headers=worker(rig.call))
    rig.lister.set(rig.cid, agent=False)
    rig.tick(0); rig.tick(60)
    assert len(rig.d.calls) == 1 and rig.last()[0] == "end"


def test_no_second_dispatch_while_one_is_pending(rig):
    rig.lister.set(rig.cid, agent=False); rig.tick(0); rig.tick(10.1)
    assert len(rig.d.calls) == 2
    rig.tick(12); rig.tick(15)
    assert len(rig.d.calls) == 2


def test_two_ticks_racing_with_an_inflight_redispatch_dispatch_once(tmp_path):
    entered, release = threading.Event(), threading.Event()

    class Slow(FlakyDispatcher):
        def dispatch(self, *a):
            super().dispatch(*a)
            if self.attempts == 2:
                entered.set(); release.wait(5)

    r = Rig(tmp_path, dispatcher=Slow())
    r.lister.set(r.cid, agent=False); r.tick(0); r.clock.t = 1010.1

    async def race():
        w = r.app.state.watcher
        t1 = asyncio.create_task(w.tick())
        await asyncio.to_thread(entered.wait, 5)
        await w.tick()  # the second tick runs while the first dispatch is still in flight
        release.set()
        await t1

    asyncio.run(race())
    assert r.d.attempts == 2


# --- what a redispatch voids ---

def test_redispatch_voids_a_confirmation_heard_by_the_dead_worker(rig):
    to_lost_card(rig.app, rig.call)
    assert action(rig.app, rig.call, "request_freeze").status_code == 200
    assert action(rig.app, rig.call, "confirm_freeze").status_code == 200
    rig.lister.set(rig.cid, agent=False); rig.tick(0); rig.tick(10.1)
    new = {**rig.call, "worker_token": rig.meta()["worker_token"]}
    r = action(rig.app, new, "freeze_card")
    assert r.status_code == 403 and "not confirmed" in r.json()["detail"]
    assert action(rig.app, new, "request_freeze").status_code == 200  # the flow is past its confirm step: the resumed agent asks again
    assert action(rig.app, new, "confirm_freeze").status_code == 200  # and the caller says yes again
    assert action(rig.app, new, "freeze_card").status_code == 200


def test_redispatch_lapses_a_pending_handoff_and_the_hop_stays_counted(rig):
    verify(rig.app, rig.call)
    rig.c.post(f"/calls/{rig.cid}/handoff", json={"to": "lost_card"}, headers=worker(rig.call))
    assert rig.app.state.calls[rig.cid]["pending_handoff"] == "lost_card"
    rig.lister.set(rig.cid, agent=False); rig.tick(0); rig.tick(10.1)
    call = rig.app.state.calls[rig.cid]
    assert call["pending_handoff"] is None and call["record"].hops == 1
    assert [(r["action"], r["outcome"]) for r in rig.rows()[-2:]] == [("handoff", "expired"), ("redispatch", "allowed")]


def test_a_failed_redispatch_is_audited_keeps_the_old_token_and_retries_later(tmp_path):
    r = Rig(tmp_path)
    old = r.call["worker_token"]
    r.d.fail, r.d.attempts = 99, 0
    r.lister.set(r.cid, agent=False); r.tick(0); r.tick(10.1)
    assert r.last() == ("redispatch", "refused", "dispatch failed")
    assert r.app.state.calls[r.cid]["dispatches"] == 1 and r.state_status(old) == 200
    r.d.fail = 0
    r.tick(20.3)  # a later tick, after the pending window
    assert r.last() == ("redispatch", "allowed", "2") and r.state_status(old) == 403


# --- the worker's first call is never refused ---

class ProbingDispatcher:
    """Plays a worker that starts the instant its dispatch is created: it reads the call's state with the token it was given."""

    def __init__(self, fail_first=False):
        self.probe, self.statuses, self.fail_first = None, [], fail_first

    def dispatch(self, agent_name, room, metadata):
        self.statuses.append(self.probe(json.loads(metadata)["worker_token"]) if self.probe else None)
        if self.fail_first and len(self.statuses) == 1:
            raise RuntimeError("timed out")


def probing_app(tmp_path, d):
    app = create_app(dispatcher=d, audit_path=str(tmp_path / "a.jsonl"), state_db=str(tmp_path / "s.db"), watch=False,
                     dispatch_sleep=lambda s: None)
    c = client(app)
    d.probe = lambda tok: c.get(f"/calls/{next(iter(app.state.calls))}/state",
                                headers={"Authorization": f"Bearer {tok}"}).status_code
    return app, c


def test_first_dispatch_stores_the_worker_hash_before_dispatching(tmp_path):
    d = ProbingDispatcher()
    app, c = probing_app(tmp_path, d)
    assert c.post("/calls").status_code == 200 and d.statuses == [409]  # 409: the token is known, the caller has not joined; a bad token is 403


def test_each_retry_attempt_stores_its_own_hash_first(tmp_path):
    d = ProbingDispatcher(fail_first=True)
    app, c = probing_app(tmp_path, d)
    assert c.post("/calls").status_code == 200 and d.statuses == [409, 409]  # 409: each token is known, the caller has not joined


def test_redispatch_stores_the_new_worker_hash_before_dispatching(tmp_path):
    d = ProbingDispatcher()
    r = Rig(tmp_path, dispatcher=d)
    d.probe = lambda tok: r.state_status(tok)
    r.lister.set(r.cid, agent=False); r.tick(0); r.tick(10.1)
    assert d.statuses[-1] == 200 and r.last() == ("redispatch", "allowed", "2")
