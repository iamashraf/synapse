"""Call-state under racing threads: each test parks one thread at the race window (Events, monkeypatched hooks) and
checks the shared state the other thread leaves. A bounded wait marks where the fixed code blocks on the app lock."""
import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

import synapse.callstate.app as cs_app
from test_callstate_store import client, make_app, mk, verify

T = 5  # seconds: the longest any wait here may take before the test fails instead of hanging


class Park:
    """Blocks the armed thread ("any": the first to arrive) once at the hook: `parked` is set when it arrives, it goes on at `go`."""

    def __init__(self):
        self.parked, self.go, self.thread = threading.Event(), threading.Event(), None

    def __call__(self):
        if self.thread is threading.current_thread() or self.thread == "any":
            self.thread = None
            self.parked.set()
            assert self.go.wait(T)


def rows(tmp_path):
    p = tmp_path / "audit.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_an_audit_row_written_outside_the_lock_never_joins_another_threads_rolled_back_batch(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    call = mk(app)
    ctx, park = app.state.ctx, Park()
    real = cs_app.PEER_AGENT

    class Peer:  # the audit row's identity lookup: the last step before the row joins a batch
        def get(self, *a):
            park()
            return real.get(*a)

        def __getattr__(self, name):
            return getattr(real, name)
    monkeypatch.setattr(cs_app, "PEER_AGENT", Peer())
    out = {}

    def b():  # a staff row: ctx.audit runs outside any mutate
        park.thread = threading.current_thread()
        try:
            ctx.audit({"id": call["call_id"], "customer_id": None}, "staff_note", "allowed", "outside row")
            out["b"] = "ok"
        except Exception as e:  # noqa: BLE001 - asserted below
            out["b"] = repr(e)
    tb = threading.Thread(target=b, daemon=True)
    tb.start()
    assert park.parked.wait(T)
    with pytest.raises(RuntimeError):
        with ctx.mutate(call["call_id"]) as c:  # A: its batch rolls back
            c["chat_consumed"] = 7
            park.go.set()
            tb.join(1)  # unfixed, B appends to A's batch and returns; fixed, B waits for the lock
            raise RuntimeError("boom")
    tb.join(T)
    assert out["b"] == "ok"
    assert [r["reason"] for r in rows(tmp_path) if r["action"] == "staff_note"] == ["outside row"]


def test_a_chat_stream_whose_client_left_before_the_first_byte_frees_its_slot(tmp_path):
    from synapse.callstate import chat_routes
    from test_callstate_chat_stream import endpoint, new_call

    app = make_app(tmp_path)
    call = new_call(app)
    open_ = endpoint(app)

    async def gone(m):
        if m["type"] == "http.response.start":
            raise OSError("client gone")

    async def body():
        for _ in range(chat_routes.MAX_STREAMS + 1):  # each one is dropped before its generator ever starts
            r = await open_(call["call_id"], "")
            with pytest.raises(Exception):
                await r({"type": "http", "method": "GET", "path": "/", "headers": [], "asgi": {"spec_version": "2.4"}},
                        asgi_receive, gone)
    asyncio.run(body())


@pytest.mark.parametrize("path,body", [("handoff", {"to": "cards"}), ("joined", {"agent": "front_door"}),
                                       ("action/list_cards", {}), ("action/connector_call", {"tool": "fx_rates", "req": "0" * 32})])
def test_a_worker_fenced_by_a_redispatch_while_its_request_waits_changes_nothing(tmp_path, monkeypatch, path, body):
    import copy

    app = make_app(tmp_path)
    call = mk(app)
    cid, park, decider = call["call_id"], Park(), app.state.decider
    real = decider.subject

    def subject(*a, **kw):  # the last step of the token gate, outside the lock
        out = real(*a, **kw)
        park()
        return out
    monkeypatch.setattr(decider, "subject", subject)
    out = {}

    def stale():  # the route runs on a threadpool thread: the first request to reach the gate parks
        park.thread = "any"
        out["r"] = client(app).post(f"/calls/{cid}/{path}", json=body,
                                    headers={"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": "PA_first"})
    th = threading.Thread(target=stale, daemon=True)
    th.start()
    assert park.parked.wait(T)
    assert app.state.watcher.redispatch(cid, True) is True  # a new worker: the old token's hash is gone
    before, n = copy.deepcopy(app.state.calls[cid]), len(rows(tmp_path))
    park.go.set()
    th.join(T)
    assert (out["r"].status_code, out["r"].json()["detail"]) == (403, "bad token")
    assert app.state.calls[cid] == before and len(rows(tmp_path)) == n


GATED = [("POST", "caller_joined", {"sid": "PA_new"}), ("POST", "reset_verification", None), ("POST", "chat/expect", {"kind": "id"}),
         ("POST", "closed", {"reason": "closed"}), ("POST", "forget", None), ("POST", "dob", {"dob": "1990-01-01"}),
         ("POST", "flow/hold", "hold"), ("POST", "guard_flag", {"kind": "other"}), ("POST", "transcript", {"who": "caller", "text": "hi", "seq": 0}),
         ("POST", "speaking", {"who": "caller", "on": True}), ("PUT", "summary", {"text": "s"}), ("PUT", "recall", {"items": ["x"]}),
         ("POST", "chat/inbound/ack", {"upto": 0}), ("GET", "state", None), ("GET", "record", None)]


@pytest.mark.parametrize("method,path,body", GATED, ids=[p for _, p, _ in GATED])
def test_a_worker_gate_route_fenced_by_a_redispatch_while_it_waits_changes_nothing(tmp_path, monkeypatch, method, path, body):
    import copy

    from synapse.callstate import flowstate

    if body == "hold":
        body = {"reason": sorted(flowstate.HOLD_REASONS)[0]}
    monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")  # chat/expect exists only then, with a code sender
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    app = make_app(tmp_path)
    call = mk(app)
    cid, park, decider = call["call_id"], Park(), app.state.decider
    real = decider.subject

    def subject(*a, **kw):  # the worker gate's token check is done; the route has not run
        out = real(*a, **kw)
        park()
        return out
    monkeypatch.setattr(decider, "subject", subject)
    out = {}

    def stale():
        park.thread = "any"
        out["r"] = client(app).request(method, f"/calls/{cid}/{path}", **({"json": body} if body is not None else {}),
                                       headers={"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": "PA_first"})
    th = threading.Thread(target=stale, daemon=True)
    th.start()
    assert park.parked.wait(T)
    assert app.state.watcher.redispatch(cid, True) is True
    before, n = copy.deepcopy(app.state.calls[cid]), len(rows(tmp_path))
    park.go.set()
    th.join(T)
    assert (out["r"].status_code, out["r"].json()["detail"]) == (403, "bad token")
    assert app.state.calls[cid] == before
    assert not [r for r in rows(tmp_path)[n:] if r.get("outcome") == "allowed"]


ESCALATION_ROUTES = [("escalate", {"trigger": "caller_request", "reason": "asked_for_person"}, "trigger"),
                     ("escalation/cancel", None, "cancel"),
                     ("escalation/media", {"identity": "agent-human-agent-0001", "event": "track_published"}, "track_seen")]


@pytest.mark.parametrize("path,body,step", ESCALATION_ROUTES, ids=[p for p, _, _ in ESCALATION_ROUTES])
def test_an_escalation_route_fenced_by_a_redispatch_before_the_engine_acts_changes_nothing(tmp_path, monkeypatch, path, body, step):
    from test_escalation_media_relay import connecting
    from test_staff_escalation import World

    w = World(tmp_path, monkeypatch)
    eng = w.app.state.escalation
    if path == "escalate":
        cid = w.c.post("/calls").json()["call_id"]
        w.ready()
    elif path == "escalation/cancel":
        cid = w.c.post("/calls").json()["call_id"]
        w.ready()
        eng.trigger(cid, "front_door", "caller_request", "asked_for_person")  # queued: no tick has offered it yet
    else:
        cid, _ = connecting(w)
    park, real = Park(), getattr(eng, step)

    def parked(*a, **kw):  # the route's token check is done; the engine has not moved anything
        park()
        return real(*a, **kw)
    monkeypatch.setattr(eng, step, parked)
    token, out = w.app.state.calls[cid]["worker_token"], {}

    def stale():
        park.thread = "any"
        out["r"] = client(w.app).post(f"/calls/{cid}/{path}", headers={"Authorization": f"Bearer {token}"},
                                      **({"json": body} if body is not None else {}))
    th = threading.Thread(target=stale, daemon=True)
    th.start()
    assert park.parked.wait(T)
    assert w.app.state.watcher.redispatch(cid, True) is True
    snap = lambda: eng.store.conn.execute("SELECT eid, state, owner, media_lost_since FROM escalations WHERE call_id=? ORDER BY eid", (cid,)).fetchall()
    before = snap()
    park.go.set()
    th.join(T)
    assert (out["r"].status_code, out["r"].json().get("detail")) == (403, "bad token"), out["r"].text
    assert snap() == before


def test_the_old_owners_media_event_never_clears_a_take_over_owners_lost_media(tmp_path, monkeypatch):
    from test_escalation_media_relay import connecting, post, worker
    from test_staff_escalation import World

    w = World(tmp_path, monkeypatch)
    cid, eid = connecting(w)
    eng = w.app.state.escalation
    assert post(w, cid, worker(w, cid)).json() == {"state": "live"}
    w.ready("sup-0001")
    park, real, n = Park(), eng.store.open_escalation_of, [0]

    def open_of(call_id):  # the route reads the row once, then relay reads it for its owner check
        n[0] += 1
        e = real(call_id)
        if n[0] == 2:
            park()
        return e
    monkeypatch.setattr(eng.store, "open_escalation_of", open_of)
    park.thread, out = "any", {}
    th = threading.Thread(target=lambda: out.setdefault("r", post(w, cid, worker(w, cid))), daemon=True)  # ann's track, again
    th.start()
    assert park.parked.wait(T)

    def take():
        eng.take_over(cid, "sup-0001")
        eng.media_lost(cid, w.t)  # sue's media drops
    tc = threading.Thread(target=take, daemon=True)
    tc.start()
    tc.join(T)  # the take-over lands while ann's event waits after its owner check
    park.go.set()
    th.join(T)
    e = eng.store.get(eid)
    assert e.owner == "sup-0001" and e.media_lost_since is not None
    assert out["r"].status_code == 409  # the engine checked the owner again in its own transaction


def test_a_call_dropped_while_the_staff_list_is_read_is_skipped_not_a_500(tmp_path, monkeypatch):
    from synapse.callstate import flowstate

    app = make_app(tmp_path)
    gone, vanished, kept = mk(app)["call_id"], mk(app)["call_id"], mk(app)["call_id"]
    real = flowstate.due_event

    def due(part, now):  # while the first call is read, a failed dispatch drops it and the next one
        with app.state.ctx.lock:
            app.state.calls.pop(gone, None)
            app.state.calls.pop(vanished, None)
        return real(part, now)
    monkeypatch.setattr(flowstate, "due_event", due)
    assert [c["id"] for c in app.state.ctx.fresh_all()] == [kept]


class ParkedReasons(frozenset):
    """ENDED_REASONS whose first membership test parks: the first step of finish, before its own lock."""
    park = None

    def __contains__(self, x):
        self.park()
        return frozenset.__contains__(self, x)


def ended_by_racing(monkeypatch, app, first, second):
    """`first` (a thread) parks on its way into finish; `second` runs meanwhile; then first goes on."""
    park = Park()
    reasons = ParkedReasons(cs_app.ENDED_REASONS)
    reasons.park = park
    monkeypatch.setattr(cs_app, "ENDED_REASONS", reasons)
    park.thread = "any"
    t1 = threading.Thread(target=first, daemon=True)
    t1.start()
    assert park.parked.wait(T)
    t2 = threading.Thread(target=second, daemon=True)
    t2.start()
    t2.join(1)  # unfixed, the second end lands while the first waits; fixed, it waits for the first's lock
    park.go.set()
    t1.join(T)
    t2.join(T)


def test_an_observer_can_never_end_a_call_so_only_the_hang_up_ends_it(tmp_path):
    """The observer's `end` was removed (2026-12-06): it is refused, writes no end row, and the caller's hang-up ends the call."""
    from test_callstate_staff_wiring import peer_client

    app = make_app(tmp_path)
    call = mk(app)
    cid = call["call_id"]
    r = peer_client(app, "observer").post(f"/calls/{cid}/interventions", json={"kind": "end", "turn": 1, "evidence": [1]})
    assert r.status_code == 409 and app.state.calls[cid]["state"] != "ended"
    client(app).post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    assert app.state.store.conn.execute("SELECT COUNT(*) FROM hitl_interventions WHERE call_id=?", (cid,)).fetchone()[0] == 0
    assert app.state.calls[cid]["ended_reason"] == "hangup"


def test_a_no_agent_end_that_loses_to_a_hang_up_counts_no_failed_start(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    call = mk(app)
    cid, counted = call["call_id"], []
    monkeypatch.setattr(app.state.watcher.starts, "no_agent", counted.append)
    ended_by_racing(monkeypatch, app, lambda: app.state.watcher.end_call(cid, "no agent"),
                    lambda: client(app).post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}))
    reason = app.state.calls[cid]["ended_reason"]
    assert counted == ([cid] if reason == "expired" else []), reason


def test_two_racing_injection_flags_escalate_once(tmp_path, monkeypatch):
    from test_handoff_triggers import new_call, world

    w = world(tmp_path, monkeypatch)
    w.ready()
    cid, h = new_call(w)
    eng, park, triggers = w.app.state.escalation, Park(), []
    real = eng.trigger

    def trigger(*a, **kw):  # the first flag's engine call waits; the second flag runs meanwhile
        triggers.append(a[0])
        park()
        return real(*a, **kw)
    monkeypatch.setattr(eng, "trigger", trigger)
    park.thread, out = "any", []
    send = lambda: out.append(client(w.app).post(f"/calls/{cid}/guard_flag", headers=h, json={"kind": "injection"}).status_code)
    t1 = threading.Thread(target=send, daemon=True)
    t1.start()
    assert park.parked.wait(T)
    t2 = threading.Thread(target=send, daemon=True)
    t2.start()
    t2.join(T)
    park.go.set()
    t1.join(T)
    assert sorted(out) == [204, 204] and triggers == [cid]
    assert [r["reason"] for r in w.rows() if r["action"] == "guard_flag" and "escalation" in r["reason"]] == ["guard escalation requested"]


def test_a_flows_load_row_flushed_by_another_request_first_is_not_a_500(tmp_path):
    app = make_app(tmp_path)
    audit_fn = app.state.flows._audit
    cell = audit_fn.__closure__[audit_fn.__code__.co_freevars.index("loads")]  # the load rows not yet written

    class Raced(list):
        def __bool__(self):  # another request pops the last row between this one's check and its pop
            if len(self):
                self.pop(0)
                return True
            return False
    cell.cell_contents = Raced(["head"])
    r = client(app).post("/calls")
    assert r.status_code == 200, r.text


def loop_stays_free(work):
    """A thread holds a lock; `work(reached, lock)` is a coroutine whose code takes that lock once it sets `reached`.
    True when the loop ran another task while the lock was still held, i.e. the lock was waited for off the loop."""
    lock, held, go, released, reached = threading.RLock(), threading.Event(), threading.Event(), threading.Event(), threading.Event()

    def hold():
        with lock:
            held.set()
            go.wait(2)  # unfixed, the loop is stuck in acquire and nobody sets go: the holder gives up
            released.set()
    th = threading.Thread(target=hold, daemon=True)
    th.start()
    assert held.wait(T)

    async def main():
        task = asyncio.create_task(work(reached, lock))
        await asyncio.to_thread(reached.wait, T)  # its answer reaches this task only when the loop is free
        seen = released.is_set()
        go.set()
        await asyncio.wait_for(task, T)
        return seen
    seen = asyncio.run(main())
    th.join(T)
    return not seen


class Reaching:
    """A lock that says when someone reaches for it."""

    def __init__(self, reached, lock):
        self.reached, self.lock = reached, lock

    def __enter__(self):
        self.reached.set()
        return self.lock.__enter__()

    def __exit__(self, *a):
        return self.lock.__exit__(*a)


async def asgi_receive():
    return {"type": "http.request", "body": b"x" * 99, "more_body": False}


def test_the_watcher_takes_its_snapshot_of_live_calls_off_the_event_loop():
    from synapse.callstate.watcher import AgentWatcher

    class Lister:
        async def list(self, room):
            return []

    async def work(reached, lock):
        state = SimpleNamespace(lock=Reaching(reached, lock), calls={})
        await AgentWatcher(state, Lister(), lambda *a: True, lambda *a: None).tick()
    assert loop_stays_free(work)


def test_a_call_requests_stored_trace_lookup_runs_off_the_event_loop():
    from opentelemetry.sdk.trace import TracerProvider

    from synapse.tracing import _TraceRequests

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def work(reached, lock):
        def stored(cid):  # an unknown or ended id: call-state reads the store under its lock
            with Reaching(reached, lock):
                return None
        mw = _TraceRequests(inner, service="callstate", provider=TracerProvider(), stored_trace=stored)
        scope = {"type": "http", "method": "GET", "path": "/calls/" + "a" * 32 + "/state", "headers": []}
        await mw(scope, asgi_receive, lambda m: asyncio.sleep(0))
    assert loop_stays_free(work)


def test_an_oversize_bodys_refusal_hook_runs_off_the_event_loop():
    from synapse.bodylimit import BodyLimit

    async def inner(scope, receive, send):
        raise AssertionError("an oversize body never reaches the app")

    async def work(reached, lock):
        def refused(match, size, headers):  # call-state audits it under its lock
            with Reaching(reached, lock):
                pass
        mw = BodyLimit(inner, 10, overrides={("POST", r"/calls/(?P<call_id>[0-9a-f]{32})/transcript"): 10}, on_refused=refused)
        scope = {"type": "http", "method": "POST", "path": "/calls/" + "a" * 32 + "/transcript", "headers": [(b"content-length", b"99")]}
        out = []

        async def send(m):
            out.append(m)
        await mw(scope, asgi_receive, send)
        assert out[0]["status"] == 413
    assert loop_stays_free(work)


def test_the_pin_hash_runs_outside_the_app_lock(tmp_path, monkeypatch):
    """One keypad verify must not hold every other call's lock for the length of a scrypt."""
    app = make_app(tmp_path)
    call = mk(app)
    held, real = [], cs_app._scrypt

    def spy(pin, salt):
        got = []

        def probe():  # a second thread: the lock is an RLock, so the owner always gets it
            got.append(app.state.lock.acquire(timeout=0.05))
            if got[0]:
                app.state.lock.release()
        t = threading.Thread(target=probe)
        t.start()
        t.join()
        held.append(not got[0])
        return real(pin, salt)
    monkeypatch.setattr(cs_app, "_scrypt", spy)
    assert verify(app, call).status_code == 200
    assert held and not any(held)


def test_the_dob_hash_runs_outside_the_app_lock(tmp_path, monkeypatch):
    pepper = "p" * 32
    app = make_app(tmp_path, dob_pepper=pepper)
    call = mk(app)
    cid, salt = "C1001", bytes(range(16))
    with app.state.lock:
        app.state.bank.execute("UPDATE customers SET dob_salt=?, dob_hash=? WHERE id=?", (salt, cs_app._dob_hash("1990-02-03", salt, pepper), cid))
        app.state.bank.commit()
    c = app.state.calls[call["call_id"]]
    c["customer_id"], c["record"].tier = cid, "voice_verified"
    held, real = [], cs_app._dob_hash

    def spy(dob, salt, pepper):
        got = []

        def probe():
            got.append(app.state.lock.acquire(timeout=0.05))
            if got[0]:
                app.state.lock.release()
        t = threading.Thread(target=probe)
        t.start()
        t.join()
        held.append(not got[0])
        return real(dob, salt, pepper)
    monkeypatch.setattr(cs_app, "_dob_hash", spy)
    r = client(app).post(f"/calls/{call['call_id']}/dob", json={"dob": "1990-02-03"},
                         headers={"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": "PA_first"})
    assert r.json() == {"verified": True}
    assert held and not any(held)


def test_a_redispatch_voids_a_write_confirmation_and_a_forget_yes(tmp_path):
    app = make_app(tmp_path)
    cid = mk(app)["call_id"]
    app.state.calls[cid]["tool_write"] = {"id": "w1", "tool": "t", "version": "v1", "args": {}, "confirmed_at": 1.0}
    app.state.calls[cid]["forget_yes"] = {"scope": "everything", "at": 1.0}
    assert app.state.watcher.redispatch(cid, True) is True
    assert app.state.calls[cid].get("tool_write") is None and "forget_yes" not in app.state.calls[cid]
