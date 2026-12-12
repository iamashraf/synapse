import asyncio
import json
import logging
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import LiveKitDispatcher, create_app, dispatch_with_retry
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


def test_dispatch_with_more_attempts_than_sleeps_reuses_the_last_sleep():
    d, sleeps = FlakyDispatcher(fail=3), []
    dispatch_with_retry(d, "agent", "r", "{}", attempts=5, sleep=sleeps.append)
    assert d.attempts == 4 and sleeps == [0.3, 0.9, 0.9]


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


@pytest.mark.parametrize("mode", ["passive", "waiting"])
def test_the_redispatch_limit_never_ends_a_call_a_person_has_or_is_coming_to(rig, mode):
    # no assistant can come (the fleet is down or busy) while a person holds the call or is queued for it: the call stays
    # theirs; it ends as "no agent" only once no person has it and none is coming
    rig.app.state.escalation = SimpleNamespace(mode=lambda cid: mode)
    rig.lister.set(rig.cid, agent=False)
    t = 0
    for _ in range(4):
        rig.tick(t); t += 10.1; rig.tick(t); t += 0.1
    assert len(rig.d.calls) == 3 and not rig.ended()  # the limit is spent and nothing more is sent, but nothing ends
    rig.app.state.escalation = SimpleNamespace(mode=lambda cid: "active")  # the person handed back, or the wait lapsed
    rig.tick(t)
    assert len(rig.d.calls) == 4 and not rig.ended()  # one more assistant is tried first: the fleet may be back
    t += 10.1
    rig.tick(t)
    assert rig.ended() and rig.last() == ("end", "allowed", "no agent")


@pytest.mark.parametrize("staffed", [True, False])
def test_the_redispatch_limit_hands_the_call_to_a_person_instead_of_ending_it(rig, staffed):
    # owner rule: call errors never end a call. Every worker full (or down) is such an error: the call is queued for a
    # person. Only when nobody can take it (no one signed in) does it end as "no agent".
    state, raised = {"mode": "active"}, []

    def trigger(cid, agent, trig, reason, **kw):
        raised.append((cid, trig, reason))
        if staffed:
            state["mode"] = "waiting"
        return SimpleNamespace(eid="e1" if staffed else None)

    rig.app.state.escalation = SimpleNamespace(mode=lambda cid: state["mode"], trigger=trigger, call_ended=lambda cid: None)
    rig.lister.set(rig.cid, agent=False)
    t = 0
    for _ in range(4):
        rig.tick(t); t += 10.1; rig.tick(t); t += 0.1
    assert len(rig.d.calls) == 3 and raised and raised[0][1:] == ("ai_flag", "cannot_help")
    assert rig.ended() is (not staffed)
    if not staffed:
        assert rig.last() == ("end", "allowed", "no agent")


def test_caller_gone_ends_call_without_redispatch(rig):
    rig.lister.set(rig.cid); rig.tick(0)
    rig.lister.set(rig.cid, agent=True, caller=False); rig.tick(1)
    rig.tick(15.0); assert not rig.ended()  # 14 s
    rig.tick(16.1); assert rig.ended()
    assert rig.last() == ("end", "allowed", "caller left") and len(rig.d.calls) == 1


@pytest.mark.parametrize("channel", ["chat", "chat+voice"])  # chat+voice: a chat whose voice leg has not joined
def test_a_chat_whose_agent_was_lost_gets_a_new_one_and_ends_at_the_limit(rig, channel):
    # a chat caller is on the chat page, never in the room: a lost job (a crash, no closed report) must not strand them
    rig.app.state.calls[rig.cid]["channel"] = channel
    rig.lister.set(rig.cid, agent=True, caller=False); rig.tick(0)
    rig.lister.set(rig.cid, agent=False, caller=False); rig.tick(1)
    rig.tick(5.1)
    assert len(rig.d.calls) == 2 and rig.meta()["resume"] is True and rig.meta()["channel"] == channel
    assert not rig.ended()
    t = 5.2
    for _ in range(3):
        t += 10.1; rig.tick(t)
    assert len(rig.d.calls) == 3 and rig.ended() and rig.last() == ("end", "allowed", "no agent")
    from synapse.workers.lines import CHAT
    last = rig.app.state.calls[rig.cid]["transcript"][-1]  # the chat page shows why: no assistant could come back
    assert (last["who"], last["text"], last["channel"]) == ("agent", CHAT.FAULT_NO_TEAM, "chat")


def test_a_voice_call_ended_for_no_agent_gets_no_line(rig):
    rig.lister.set(rig.cid, agent=False)
    t = 0
    for _ in range(4):
        rig.tick(t); t += 10.1; rig.tick(t); t += 0.1
    assert rig.ended() and not rig.app.state.calls[rig.cid].get("transcript")


def test_a_chat_whose_agent_was_lost_stays_while_a_person_has_it(rig):
    rig.app.state.calls[rig.cid]["channel"] = "chat"
    rig.app.state.escalation = SimpleNamespace(mode=lambda cid: "passive")
    rig.lister.set(rig.cid, agent=False, caller=False)
    t = 0
    for _ in range(6):
        rig.tick(t); t += 10.1
    assert len(rig.d.calls) == 3 and not rig.ended()


def test_caller_slow_to_join_is_left_alone(rig):
    rig.lister.set(rig.cid, agent=True, caller=False)
    for t in range(0, 580, 20):
        rig.tick(t)
    assert not rig.ended() and len(rig.d.calls) == 1
    rig.lister.set(rig.cid, agent=False, caller=False)
    for t in range(580, 600, 20):
        rig.tick(t)
    assert not rig.ended() and len(rig.d.calls) == 1  # the watcher's own sweep ends it at the token life (600 s), not before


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


# --- a redispatch after a call-state restart; the watcher never fails quietly ---

def restarted(r):
    """A new app on the same state.db, as after a call-state restart."""
    app = create_app(dispatcher=r.d, audit_path=str(r.audit), state_db=str(r.audit.parent / "state.db"), lister=r.lister,
                     watch=False, clock=r.clock, dispatch_sleep=r.sleeps.append)
    app.state.calls[r.cid]["caller_sid"] = SID  # the rig sets it in memory only (see Rig.__init__), so it is not in state.db
    r.app, r.c = app, client(app)
    return app


def test_redispatch_after_a_callstate_restart_works(tmp_path):
    r = Rig(tmp_path)
    old = r.call["worker_token"]
    restarted(r)
    assert "worker_token" not in r.app.state.calls[r.cid]  # plain tokens are not stored
    r.lister.set(r.cid); r.tick(0)
    r.lister.set(r.cid, agent=False); r.tick(1); r.tick(5.1)
    assert len(r.d.calls) == 2 and r.last() == ("redispatch", "allowed", "2")
    new = r.meta()["worker_token"]
    assert r.state_status(old) == 403 and r.state_status(new) == 200


def test_a_failed_redispatch_after_a_restart_restores_nothing_it_never_had(tmp_path):
    r = Rig(tmp_path)
    restarted(r)
    r.d.fail, r.d.attempts = 99, 0
    r.lister.set(r.cid, agent=False); r.tick(0); r.tick(10.1)
    assert r.last() == ("redispatch", "refused", "dispatch failed")
    assert r.app.state.calls[r.cid]["dispatches"] == 1


def test_tick_logs_a_listing_error_by_type_and_audits_it_once(rig, caplog):
    rig.lister.error = KeyError("secret caller text")
    with caplog.at_level(logging.WARNING):
        rig.tick(0); rig.tick(5)
    assert f"call {rig.cid}: watcher error: KeyError" in caplog.text and "secret caller text" not in caplog.text
    errors = [x for x in rig.rows() if x["action"] == "watcher"]
    assert [(x["outcome"], x["reason"]) for x in errors] == [("refused", "error KeyError")]
    rig.lister.error = ValueError("x")  # a different type is audited again
    rig.tick(10)
    assert [x["reason"] for x in rig.rows() if x["action"] == "watcher"] == ["error KeyError", "error ValueError"]


def test_one_call_failing_does_not_skip_the_calls_after_it(tmp_path):
    r = Rig(tmp_path)
    second = r.c.post("/calls").json()["call_id"]
    bad = r.lister.list

    async def list_(room):
        if room == f"call-{r.cid}":
            raise RuntimeError("x")
        return await bad(room)
    r.lister.list = list_
    r.lister.set(second, agent=False)
    r.tick(0); r.tick(10.1)
    assert [json.loads(c[2])["call_id"] for c in r.d.calls[2:]] == [second]  # the second call was redispatched


def test_a_redispatch_that_raises_counts_toward_the_limit(rig, monkeypatch, caplog):
    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(rig.app.state.watcher, "redispatch", boom)
    rig.lister.set(rig.cid, agent=False)
    t = 0
    with caplog.at_level(logging.WARNING):
        for _ in range(4):
            rig.tick(t); t += 10.1; rig.tick(t); t += 0.1
    assert rig.ended() and rig.last() == ("end", "allowed", "no agent")
    assert f"call {rig.cid}: watcher error: RuntimeError" in caplog.text


def test_cancellation_propagates_out_of_a_tick(rig):
    async def cancelled(room):
        raise asyncio.CancelledError
    rig.lister.list = cancelled
    with pytest.raises(asyncio.CancelledError):
        rig.tick(0)


def test_run_logs_a_tick_error_by_type_and_keeps_going(rig, monkeypatch, caplog):
    ticks = []

    async def tick():
        ticks.append(1)
        if len(ticks) == 1:
            raise OSError("secret text")
        raise asyncio.CancelledError
    w = rig.app.state.watcher
    monkeypatch.setattr(w, "tick", tick)
    w.interval = 0
    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        asyncio.run(w.run())
    assert len(ticks) == 2 and "watcher error: OSError" in caplog.text and "secret text" not in caplog.text


# --- a failed dispatch attempt cleans up what it may have created ---

class FakeLiveKitAPI:
    calls: list = []
    create_error: Exception | None = None
    list_error: Exception | None = None
    existing = [SimpleNamespace(id="D1", agent_name="agent", metadata="{}"), SimpleNamespace(id="D2", agent_name="other", metadata="{}"),
                SimpleNamespace(id="D3", agent_name="agent", metadata="{}")]

    def __init__(self, *a, **kw):
        self.agent_dispatch = self

    async def create_dispatch(self, req):
        self.calls.append(("create", req.room))
        if self.create_error:
            raise self.create_error

    async def list_dispatch(self, room):
        self.calls.append(("list", room))
        if self.list_error:
            raise self.list_error
        return self.existing

    async def delete_dispatch(self, dispatch_id, room):
        self.calls.append(("delete", dispatch_id, room))

    async def aclose(self):
        pass


@pytest.fixture
def fake_lk(monkeypatch):
    from livekit import api
    monkeypatch.setattr(api, "LiveKitAPI", FakeLiveKitAPI)
    monkeypatch.setattr(FakeLiveKitAPI, "calls", [])
    monkeypatch.setattr(FakeLiveKitAPI, "create_error", None)
    monkeypatch.setattr(FakeLiveKitAPI, "list_error", None)
    return FakeLiveKitAPI


def test_a_failed_attempt_deletes_the_agent_dispatches_in_that_room_and_still_raises(fake_lk):
    fake_lk.create_error = TimeoutError()
    with pytest.raises(TimeoutError):
        LiveKitDispatcher("k", "s").dispatch("agent", "call-1", "{}")
    assert fake_lk.calls == [("create", "call-1"), ("list", "call-1"), ("delete", "D1", "call-1"), ("delete", "D3", "call-1")]


def test_a_failed_attempt_deletes_only_its_own_dispatch_not_the_live_workers(fake_lk, monkeypatch):
    fake_lk.create_error = TimeoutError()
    monkeypatch.setattr(fake_lk, "existing", [SimpleNamespace(id="MINE", agent_name="agent", metadata='{"t": 1}'),
                                              SimpleNamespace(id="LIVE", agent_name="agent", metadata='{"t": 0}')])
    with pytest.raises(TimeoutError):
        LiveKitDispatcher("k", "s").dispatch("agent", "call-1", '{"t": 1}')
    assert ("delete", "MINE", "call-1") in fake_lk.calls and ("delete", "LIVE", "call-1") not in fake_lk.calls


def test_a_successful_attempt_deletes_nothing(fake_lk):
    LiveKitDispatcher("k", "s").dispatch("agent", "call-1", "{}")
    assert fake_lk.calls == [("create", "call-1")]


def test_a_failing_cleanup_is_swallowed_and_logged_by_type(fake_lk, caplog):
    fake_lk.create_error, fake_lk.list_error = RuntimeError("down"), KeyError("secret")
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError, match="down"):
        LiveKitDispatcher("k", "s").dispatch("agent", "call-1", "{}")
    assert "KeyError" in caplog.text and "secret" not in caplog.text


def test_a_failed_token_restore_warns_with_the_call_and_the_error_type_and_no_token(tmp_path, monkeypatch, caplog):
    import sqlite3
    from synapse.callstate.store import Store
    r = Rig(tmp_path)
    old = r.call["worker_token"]
    old_hash = r.app.state.calls[r.cid]["worker_hash"]
    r.d.fail, r.d.attempts = 99, 0
    real, seen = Store.save_call, []

    def save(self, call, *a):
        if r.d.attempts >= 3:  # every dispatch attempt failed: this is the restore
            raise sqlite3.OperationalError("secret disk text")
        seen.append(1)
        return real(self, call, *a)
    monkeypatch.setattr(Store, "save_call", save)
    r.lister.set(r.cid, agent=False)
    with caplog.at_level(logging.WARNING):
        r.tick(0); r.tick(10.1)
    new = json.loads(r.d.calls[-1][2])["worker_token"]
    warns = [m for m in (x.getMessage() for x in caplog.records) if "could not restore" in m]
    assert len(warns) == 1 and r.cid in warns[0] and "HTTPException" in warns[0]  # mutate wraps the database error as its 503
    for secret in (old, old_hash, new, "secret disk text"):
        assert secret not in caplog.text


# --- the service alert's call-start signal ---

def test_a_failed_start_and_a_call_ended_for_want_of_an_agent_feed_the_streak_and_an_agent_resets_it(tmp_path):
    r = Rig(tmp_path)
    starts = r.app.state.service.starts
    r.d.fail = 99  # every dispatch fails from here
    assert r.c.post("/calls").status_code == 502
    assert (starts.misses, starts.reason) == (1, "dispatch_failing")
    r.lister.set(r.cid, agent=False)
    t = 0
    for _ in range(4):
        r.tick(t); t += 10.1; r.tick(t); t += 0.1
    assert r.ended() and (starts.misses, starts.reason) == (2, "agent_not_joining")
    r.d.fail = 0
    cid = r.c.post("/calls").json()["call_id"]
    r.lister.set(cid); r.tick(t)
    assert (starts.misses, starts.reason) == (0, None)
