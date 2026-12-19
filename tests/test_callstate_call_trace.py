"""One trace per call: every request for a call joins the trace of its creation request."""
import json
import sqlite3

import pytest

from synapse.callstate.store import Store
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from tests.test_call_story import world  # noqa: F401 (fixture)
from tests.test_callstate_staff_wiring import ORIGIN, STAFF

FORGED = "0af7651916cd43dd8448eb211c80319c"
FORGED_TP = f"00-{FORGED}-b7ad6b7169203331-01"


class Capture:
    def __init__(self):
        self.metas = []

    def dispatch(self, agent_name, room, metadata):
        self.metas.append(json.loads(metadata))


@pytest.fixture
def env(tmp_path, monkeypatch, mem):
    provider, exp = mem
    cap = Capture()
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    f.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    app = create_app(dispatcher=cap, audit_path=str(tmp_path / "audit.jsonl"), tracer_provider=provider)
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), exp, cap


def test_every_request_of_a_call_shares_its_creation_trace(env):
    app, c, exp, cap = env
    call = c.post("/calls").json()
    cid, call_obj = call["call_id"], app.state.calls[call["call_id"]]
    tid, sid = call_obj["trace_id"], call_obj["trace_span"]
    assert len(tid) == 32 and len(sid) == 16
    wk = {"Authorization": f"Bearer {call_obj['worker_token']}", "X-Caller-Sid": "PA_first"}
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=wk).status_code == 200
    assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=wk).status_code == 204
    assert c.get(f"/staff/calls/{cid}", headers={"X-Staff-Token": STAFF}).json()["trace_id"] == tid
    assert c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert c.post(f"/calls/{cid}/closed", headers=wk).status_code == 200
    spans = exp.get_finished_spans()
    members = [s for s in spans if "staff" not in s.name]
    assert len(spans) == len(members) == 5 and {format(s.context.trace_id, "032x") for s in members} == {tid}  # the staff read: none
    for s in members:
        if "end" in s.name or "closed" in s.name or "transcript" in s.name:
            assert format(s.parent.span_id, "016x") == sid
    roots = [s for s in members if s.parent is None]
    assert [s.name for s in roots] == ["callstate POST /calls"] and format(roots[0].context.span_id, "016x") == sid


def test_a_staff_read_exports_nothing_and_a_staff_action_is_a_linked_root(env):
    """D2: a console view, hours after the call, must not stretch the call's trace, nor add a second trace to its session: a
    staff read exports nothing. A staff action is its own trace that links back."""
    app, c, exp, _ = env
    call = c.post("/calls").json()
    cid, stored = call["call_id"], app.state.calls[call["call_id"]]
    exp.clear()
    for path in (f"/staff/calls/{cid}", f"/staff/calls/{cid}/actions", f"/staff/calls/{cid}/explain"):
        assert c.get(path, headers={"X-Staff-Token": STAFF}).status_code == 200, path
    assert exp.get_finished_spans() == ()
    assert c.post(f"/staff/calls/{cid}/coach", headers={"X-Staff-Token": STAFF}).status_code == 422  # past the staff check
    s = [s for s in exp.get_finished_spans() if "staff" in s.name][0]
    assert s.parent is None and format(s.context.trace_id, "032x") != stored["trace_id"]
    assert [(format(l.context.trace_id, "032x"), format(l.context.span_id, "016x")) for l in s.links] == [
        (stored["trace_id"], stored["trace_span"])]
    assert s.attributes["langfuse.session.id"] == cid  # still found by call, in the session view


def test_dispatch_metadata_carries_the_call_trace(env):
    app, c, _, cap = env
    cid = c.post("/calls").json()["call_id"]
    call = app.state.calls[cid]
    assert cap.metas[0]["traceparent"] == f"00-{call['trace_id']}-{call['trace_span']}-01"
    assert set(cap.metas[0]) == {"call_id", "worker_token", "resume", "channel", "traceparent"}


def test_a_header_never_moves_a_call_route_out_of_the_calls_trace(env):
    app, c, exp, _ = env  # the worker joins through the dispatch metadata, not a header
    call = c.post("/calls").json()
    wk = app.state.calls[call["call_id"]]["worker_token"]
    c.post(f"/calls/{call['call_id']}/transcript", json={"who": "caller", "text": "hi", "seq": 0},
           headers={"Authorization": f"Bearer {wk}", "traceparent": FORGED_TP})
    s = [s for s in exp.get_finished_spans() if "transcript" in s.name][0]
    assert format(s.context.trace_id, "032x") == app.state.calls[call["call_id"]]["trace_id"]
    assert [format(l.context.trace_id, "032x") for l in s.links] == [FORGED]  # the claim is kept as a link only


def test_call_a_token_with_call_b_trace_writes_nothing_into_b(env):
    app, c, exp, _ = env
    a, b = c.post("/calls").json(), c.post("/calls").json()
    tb = app.state.calls[b["call_id"]]["trace_id"]
    wk = app.state.calls[a["call_id"]]["worker_token"]
    c.post(f"/calls/{a['call_id']}/closed", headers={"Authorization": f"Bearer {wk}", "traceparent": f"00-{tb}-b7ad6b7169203331-01"})
    s = [s for s in exp.get_finished_spans() if s.name.endswith("/closed")][0]
    assert format(s.context.trace_id, "032x") == app.state.calls[a["call_id"]]["trace_id"] != tb


@pytest.mark.parametrize("flags", ["01", "00"])
def test_creation_ignores_any_traceparent_even_with_a_junk_bearer(env, flags):
    app, c, exp, cap = env
    r = c.post("/calls", headers={"Authorization": "Bearer x", "traceparent": f"00-{FORGED}-b7ad6b7169203331-{flags}"})
    call = app.state.calls[r.json()["call_id"]]
    assert call["trace_id"] != FORGED and cap.metas[0]["traceparent"].endswith("-01")
    root = [s for s in exp.get_finished_spans() if s.name == "callstate POST /calls"][0]
    assert root.parent is None and format(root.context.trace_id, "032x") == call["trace_id"]
    assert call["trace_span"] == format(root.context.span_id, "016x")


def test_a_staff_action_is_labelled_console_not_caller(env):
    app, c, exp, _ = env
    cid = c.post("/calls").json()["call_id"]
    c.post(f"/staff/calls/{cid}/coach", headers={"X-Staff-Token": STAFF})
    s = [s for s in exp.get_finished_spans() if "staff" in s.name][0]
    assert s.attributes["langfuse.observation.metadata.agent"] == "console"


def test_a_corrupt_stored_value_or_a_failing_lookup_never_dangles_and_the_request_succeeds(env):
    app, c, exp, _ = env
    call = c.post("/calls").json()
    stored = app.state.calls[call["call_id"]]
    stored["trace_span"] = "zz"
    assert c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    s = [s for s in exp.get_finished_spans() if s.name.endswith("/end")][0]
    # a good trace id with a bad span: this span becomes the call's root, and its id replaces the bad one
    assert format(s.context.trace_id, "032x") == stored["trace_id"] and s.parent is None
    stored = app.state.calls[call["call_id"]]
    assert stored["trace_span"] == format(s.context.span_id, "016x")
    stored["trace_id"] = "nothex"
    other = c.post("/calls").json()
    app.state.store.trace_of = lambda cid: 1 / 0
    assert c.get(f"/calls/{'b' * 32}/state").status_code in (403, 404, 422)  # the lookup raised: still answered
    assert c.post(f"/calls/{call['call_id']}/closed").status_code in (403, 409)
    assert other["call_id"]


def _dangling(spans):
    ids = {(s.context.trace_id, s.context.span_id) for s in spans}
    return [s.name for s in spans if s.parent is not None and (s.parent.trace_id, s.parent.span_id) not in ids]


def test_an_old_row_with_no_span_makes_its_first_exported_span_the_root_and_keeps_its_id(env):
    """A row stored before span ids were kept: no made-up parent. The first authenticated request is the call's root in the
    stored trace; its id is kept (cache and row), so every later span hangs on it."""
    app, c, exp, _ = env
    call = c.post("/calls").json()
    cid, stored = call["call_id"], app.state.calls[call["call_id"]]
    wk = {"Authorization": f"Bearer {stored['worker_token']}", "X-Caller-Sid": "PA_first"}
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=wk).status_code == 200
    stored = app.state.calls[cid]
    stored["trace_span"] = None
    app.state.store.conn.execute("UPDATE calls SET trace_span=NULL WHERE id=?", (cid,))
    exp.clear()
    c.get(f"/calls/{cid}/state")  # no credential
    assert c.get(f"/staff/calls/{cid}", headers={"X-Staff-Token": STAFF}).status_code == 200  # a link would point at nothing
    assert exp.get_finished_spans() == () and stored["trace_span"] is None
    # the first authenticated request: its guard.verdict moment hangs on the root id made before the handler ran
    assert c.post(f"/calls/{cid}/guard_flag", json={"kind": "injection"}, headers=wk).status_code == 204
    root = [s for s in exp.get_finished_spans() if s.name.endswith("/guard_flag")][0]
    rid = format(root.context.span_id, "016x")
    assert root.parent is None and format(root.context.trace_id, "032x") == stored["trace_id"]
    assert [s.parent.span_id for s in exp.get_finished_spans() if s.name == "guard.verdict"] == [root.context.span_id]
    names = [s.name for s in exp.get_finished_spans()]
    assert names.index("guard.verdict") > names.index(root.name)  # the moment waited for its root
    assert app.state.calls[cid]["trace_span"] == rid == app.state.store.trace_of(cid)[1]
    assert c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    spans = exp.get_finished_spans()
    assert [s for s in spans if s.name.endswith("/end")][0].parent.span_id == root.context.span_id
    assert _dangling(spans) == []
    assert {format(s.context.trace_id, "032x") for s in spans} == {stored["trace_id"]}


def _old_row(app, c, call):
    """Make a live call look like a row stored before span ids were kept."""
    cid = call["call_id"]
    wk = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": "PA_first"}
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=wk).status_code == 200
    app.state.calls[cid]["trace_span"] = None
    app.state.store.conn.execute("UPDATE calls SET trace_span=NULL WHERE id=?", (cid,))
    return cid, wk


def _roots(spans, trace_id):
    return [s for s in spans if s.parent is None and format(s.context.trace_id, "032x") == trace_id]


def test_a_refused_call_creation_exports_nothing(env):
    """A refusal is not a call: an origin refusal and a line nobody serves export no root. The created call exports
    exactly one, named for the call."""
    app, c, exp, cap = env
    assert TestClient(app, base_url=ORIGIN, headers={"Origin": "http://evil.example"}).post("/calls").status_code == 403
    assert c.post("/calls", json={"to_number": "+15550000000"}).status_code == 503
    assert exp.get_finished_spans() == ()
    cid = c.post("/calls").json()["call_id"]
    [root] = exp.get_finished_spans()
    assert root.attributes["langfuse.session.id"] == cid and root.parent is None
    assert (format(root.context.trace_id, "032x"), format(root.context.span_id, "016x")) == app.state.store.trace_of(cid)


def test_a_failed_dispatch_exports_the_root_its_traceparent_names(env):
    """A dispatch that failed (a timeout, say) may still have reached a worker, which hangs its spans on the traceparent
    it was given: the creation span exports, named for its call, though the row is removed."""
    app, c, exp, cap = env

    def fails(agent_name, room, metadata):
        cap.metas.append(json.loads(metadata))
        raise TimeoutError("dispatch")
    cap.dispatch = fails
    assert c.post("/calls").status_code == 502
    [root] = exp.get_finished_spans()
    assert root.parent is None and root.attributes["langfuse.session.id"] == cap.metas[0]["call_id"]
    assert {m["traceparent"] for m in cap.metas} == {f"00-{root.context.trace_id:032x}-{root.context.span_id:016x}-01"}


def test_an_old_row_adoption_that_loses_a_race_exports_nothing(env, monkeypatch):
    """Two requests on an old row: the one that keeps its root id first is the call's only root; the other exports nothing
    (no second root), and its moment is dropped with it."""
    from synapse import tracing
    app, c, exp, _ = env
    cid, wk = _old_row(app, c, c.post("/calls").json())
    exp.clear()
    real, fired = tracing._call_root, []

    def racing(stored, call_id):
        root = real(stored, call_id)
        if call_id == cid and not fired:  # the loser has read the row; the winner runs to its end before the loser goes on
            fired.append(1)
            assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=wk).status_code == 204
        return root
    monkeypatch.setattr(tracing, "_call_root", racing)
    assert c.post(f"/calls/{cid}/guard_flag", json={"kind": "injection"}, headers=wk).status_code == 204
    spans = exp.get_finished_spans()
    tid = app.state.calls[cid]["trace_id"]
    [root] = _roots(spans, tid)
    assert root.name.endswith("/transcript") and [s.name for s in spans] == [root.name]  # the loser and its moment: nothing
    assert app.state.calls[cid]["trace_span"] == format(root.context.span_id, "016x") == app.state.store.trace_of(cid)[1]


def test_an_old_row_adoption_with_the_lock_busy_exports_nothing_and_the_next_request_adopts(env, monkeypatch):
    import threading

    from synapse.callstate import app as app_module
    app, c, exp, _ = env
    cid, wk = _old_row(app, c, c.post("/calls").json())
    exp.clear()
    monkeypatch.setattr(app_module, "LOCK_WAIT_S", 0.2)
    held, done = threading.Event(), threading.Event()

    def hold():
        with app.state.lock:
            held.set()
            done.wait(10)
    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    try:
        c.post(f"/calls/{cid}/guard_flag", json={"kind": "injection"}, headers=wk)  # authenticated, then the lock is busy
    finally:
        done.set()
        t.join()
    assert exp.get_finished_spans() == () and app.state.calls[cid]["trace_span"] is None
    assert app.state.store.trace_of(cid)[1] is None
    assert c.post(f"/calls/{cid}/guard_flag", json={"kind": "injection"}, headers=wk).status_code == 204
    assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=wk).status_code == 204
    spans = exp.get_finished_spans()
    [root] = _roots(spans, app.state.calls[cid]["trace_id"])
    assert app.state.calls[cid]["trace_span"] == format(root.context.span_id, "016x")
    assert _dangling(spans) == [] and any(s.name == "guard.verdict" for s in spans)


def test_an_adopting_root_export_that_raises_exports_no_moment_and_keeps_the_row(env, monkeypatch):
    """The moment of an adopting request hangs on the root it makes: if that root cannot be exported, neither is the
    moment, and the row does not name a root that never left."""
    from synapse import tracing
    app, c, exp, _ = env
    cid, wk = _old_row(app, c, c.post("/calls").json())
    exp.clear()
    real = tracing._TraceRequests._export_scratch

    def boom(self, *a, **kw):
        if tracing._ADOPT.get():
            raise RuntimeError("export")
        return real(self, *a, **kw)
    monkeypatch.setattr(tracing._TraceRequests, "_export_scratch", boom)
    assert c.post(f"/calls/{cid}/guard_flag", json={"kind": "injection"}, headers=wk).status_code == 204
    assert exp.get_finished_spans() == ()
    assert app.state.calls[cid]["trace_span"] is None and app.state.store.trace_of(cid)[1] is None
    monkeypatch.setattr(tracing._TraceRequests, "_export_scratch", real)
    assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=wk).status_code == 204
    spans = exp.get_finished_spans()
    [root] = _roots(spans, app.state.calls[cid]["trace_id"])
    assert root.name.endswith("/transcript") and _dangling(spans) == []
    assert app.state.calls[cid]["trace_span"] == format(root.context.span_id, "016x") == app.state.store.trace_of(cid)[1]


@pytest.mark.parametrize("second", ["db", "lock"])
def test_an_adoption_root_is_stored_only_once_exported_whatever_fails_after_its_export_raises(env, monkeypatch, second):
    """No dangling traces: no stored root id ever names a span that did not export. The adopting root export raises, then
    every later write fails (a DB error, or the app lock held elsewhere): the row and cache never named that root, a moment
    off any request exports nothing, and the next authenticated request makes the call's one root."""
    import threading

    from synapse import tracing
    from synapse.callstate import app as app_module
    app, c, exp, _ = env
    cid, wk = _old_row(app, c, c.post("/calls").json())
    exp.clear()
    monkeypatch.setattr(app_module, "LOCK_WAIT_S", 0.2)
    real_export, real_write = tracing._TraceRequests._export_scratch, type(app.state.store).set_trace_span
    seen, failing, held, release, holders = [], [], threading.Event(), threading.Event(), []

    def hold():
        with app.state.lock:
            held.set()
            release.wait(10)

    def boom(self, *a, **kw):
        if not tracing._ADOPT.get():
            return real_export(self, *a, **kw)
        seen.append((app.state.calls[cid]["trace_span"], app.state.store.trace_of(cid)[1]))
        failing.append(1)
        if second == "lock":  # any step after this one finds the app lock taken
            holders.append(threading.Thread(target=hold))
            holders[0].start()
            held.wait(0.5)
        raise RuntimeError("export")

    def write(self, *a, **kw):
        if failing and second == "db":
            raise sqlite3.OperationalError("disk I/O error")
        return real_write(self, *a, **kw)
    monkeypatch.setattr(tracing._TraceRequests, "_export_scratch", boom)
    monkeypatch.setattr(type(app.state.store), "set_trace_span", write)
    try:
        assert c.post(f"/calls/{cid}/guard_flag", json={"kind": "injection"}, headers=wk).status_code == 204
    finally:
        release.set()
        for t in holders:
            t.join()
    assert seen == [(None, None)]  # nothing named the root while it was being exported
    assert exp.get_finished_spans() == ()
    assert app.state.calls[cid]["trace_span"] is None and app.state.store.trace_of(cid)[1] is None
    tracing.emit_span("escalation.move", {}, cid)  # off any request: the call has no root, so nothing
    assert exp.get_finished_spans() == ()
    failing.clear()
    monkeypatch.setattr(tracing._TraceRequests, "_export_scratch", real_export)
    assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=wk).status_code == 204
    spans = exp.get_finished_spans()
    [root] = _roots(spans, app.state.calls[cid]["trace_id"])
    assert app.state.calls[cid]["trace_span"] == format(root.context.span_id, "016x") == app.state.store.trace_of(cid)[1]
    assert _dangling(spans) == []


def test_two_adoptions_of_one_old_row_make_the_same_root_id():
    """The adopted root id comes from the trace id: a lost write, a crash or a restart re-exports the same id, never a second root."""
    import hashlib

    from synapse import tracing
    tid = "a" * 32
    one, two = (tracing._call_root(lambda cid: (tid, None), "c1") for _ in range(2))
    ids = [tracing.trace.get_current_span(r[0]).get_span_context().span_id for r in (one, two)]
    assert ids[0] == ids[1] == int.from_bytes(hashlib.sha256(b"synapse-root:" + tid.encode()).digest()[:8], "big")
    assert one[1] == two[1] == ""


def _ended_old_row(app, c):
    """An ended call read from the store only, its row stored before span ids were kept."""
    call = c.post("/calls").json()
    cid, keypad = call["call_id"], {"X-Keypad-Token": call["keypad_token"]}
    assert c.post(f"/calls/{cid}/end", headers=keypad).status_code == 200
    app.state.calls.pop(cid, None)  # evicted: only the store has it
    app.state.store.conn.execute("UPDATE calls SET trace_span=NULL WHERE id=?", (cid,))
    return cid, keypad


def _failing_writes(monkeypatch, app, n):
    """set_trace_span raises for its first n calls, then writes. Returns the call count."""
    real_write, calls = type(app.state.store).set_trace_span, []

    def write(self, *a, **kw):
        calls.append(1)
        if len(calls) <= n:
            raise sqlite3.OperationalError("disk I/O error")
        return real_write(self, *a, **kw)
    monkeypatch.setattr(type(app.state.store), "set_trace_span", write)
    return calls


def test_an_ended_call_adoption_retries_a_failed_row_write_once(env, monkeypatch):
    """Langfuse keeps a second export of one span id as a second observation, so a lost write must not lead to a
    re-adoption: the write is tried once more before the request ends, and the row keeps the one exported root."""
    app, c, exp, _ = env
    cid, keypad = _ended_old_row(app, c)
    exp.clear()
    tries = _failing_writes(monkeypatch, app, 1)
    assert c.get(f"/calls/{cid}/transcript/export", headers=keypad).status_code == 200
    assert len(tries) == 2
    assert c.get(f"/calls/{cid}/transcript/export", headers=keypad).status_code == 200
    spans = exp.get_finished_spans()
    tid, rid = app.state.store.trace_of(cid)
    assert len(spans) == 2 and _dangling(spans) == [] and len(_roots(spans, tid)) == 1
    assert _roots(spans, tid)[0].context.span_id == int(rid, 16)


def test_an_ended_call_adoption_whose_row_writes_fail_keeps_the_id_and_never_exports_a_second_root(env, monkeypatch):
    """Both writes fail: call-state keeps the exported id in process, so the next request hangs on that root instead
    of exporting it again."""
    app, c, exp, _ = env
    cid, keypad = _ended_old_row(app, c)
    exp.clear()
    tries = _failing_writes(monkeypatch, app, 2)
    assert c.get(f"/calls/{cid}/transcript/export", headers=keypad).status_code == 200
    assert len(tries) == 2 and app.state.store.trace_of(cid)[1] is None
    assert c.get(f"/calls/{cid}/transcript/export", headers=keypad).status_code == 200
    assert len(tries) == 2  # no second adoption
    spans = exp.get_finished_spans()
    tid = app.state.store.trace_of(cid)[0]
    roots = _roots(spans, tid)
    assert len(spans) == 2 and _dangling(spans) == [] and len(roots) == 1
    assert [s.parent.span_id for s in spans if s.parent is not None] == [roots[0].context.span_id]


def test_an_adoption_write_that_changes_no_row_is_an_error_and_names_nothing(env, monkeypatch, caplog):
    """Under the app lock, after the check passed, a row write that changes nothing means another writer took the row:
    logged as an error, and this process never names its own id over the row's."""
    app, c, exp, _ = env
    call = c.post("/calls").json()
    cid, keypad = call["call_id"], {"X-Keypad-Token": call["keypad_token"]}
    assert c.post(f"/calls/{cid}/end", headers=keypad).status_code == 200
    app.state.calls.pop(cid, None)
    app.state.store.conn.execute("UPDATE calls SET trace_span=NULL WHERE id=?", (cid,))
    monkeypatch.setattr(type(app.state.store), "set_trace_span", lambda self, *a, **kw: False)
    with caplog.at_level("ERROR", logger="synapse.callstate"):
        assert c.get(f"/calls/{cid}/transcript/export", headers=keypad).status_code == 200
    assert any(r.levelname == "ERROR" and "another writer" in r.getMessage() for r in caplog.records)
    assert app.state.store.trace_of(cid)[1] is None
    live = c.post("/calls").json()["call_id"]  # a live call's cache does not take the id over the row's either
    lwk = {"Authorization": f"Bearer {app.state.calls[live]['worker_token']}", "X-Caller-Sid": "PA_first"}
    _old_row(app, c, {"call_id": live})
    assert c.post(f"/calls/{live}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=lwk).status_code == 204
    assert app.state.calls[live]["trace_span"] is None


def test_a_live_old_row_gets_its_root_at_start_so_a_redispatch_carries_a_traceparent(env, mem, tmp_path):
    """A row stored before span ids were kept and still live across a deploy: the restart adopts its root (the derived id,
    starting when the call did), so a redispatched worker hangs its spans on it. An ended old row and a kept root are untouched."""
    from synapse import tracing
    app, c, exp, cap = env
    live, ended, kept = (c.post("/calls").json() for _ in range(3))
    _old_row(app, c, live)
    assert c.post(f"/calls/{ended['call_id']}/end", headers={"X-Keypad-Token": ended["keypad_token"]}).status_code == 200
    app.state.store.conn.execute("UPDATE calls SET trace_span=NULL WHERE id=?", (ended["call_id"],))  # an ended old row
    kept_ids = app.state.store.trace_of(kept["call_id"])
    exp.clear()
    app2 = create_app(dispatcher=cap, audit_path=str(tmp_path / "audit.jsonl"), tracer_provider=mem[0])  # a restart
    lid = live["call_id"]
    tid = app2.state.store.trace_of(lid)[0]
    want = tracing.trace.get_current_span(tracing._call_root(lambda _: (tid, None), lid)[0]).get_span_context().span_id
    [root] = exp.get_finished_spans()
    assert root.parent is None and (root.context.trace_id, root.context.span_id) == (int(tid, 16), want)
    assert root.attributes["langfuse.session.id"] == lid
    assert root.start_time == int(app2.state.calls[lid]["created_at"] * 1e9)
    assert app2.state.calls[lid]["trace_span"] == format(want, "016x") == app2.state.store.trace_of(lid)[1]
    assert app2.state.store.trace_of(ended["call_id"])[1] is None
    assert app2.state.store.trace_of(kept["call_id"]) == kept_ids
    cap.metas.clear()
    assert app2.state.watcher.redispatch(lid, True)
    assert cap.metas[-1]["traceparent"] == f"00-{tid}-{format(want, '016x')}-01"


def test_an_ended_call_after_a_restart_still_joins_its_trace(tmp_path, monkeypatch, mem):
    provider, exp = mem
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    f.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    mk = lambda: create_app(dispatcher=Capture(), audit_path=str(tmp_path / "audit.jsonl"), tracer_provider=provider,
                            state_db=str(tmp_path / "s.db"))
    app = mk()
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = c.post("/calls").json()
    tid = app.state.calls[call["call_id"]]["trace_id"]
    c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    app2 = mk()
    c2 = TestClient(app2, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert call["call_id"] not in app2.state.calls
    c2.post(f"/staff/calls/{call['call_id']}/coach", headers={"X-Staff-Token": STAFF})
    s = [s for s in exp.get_finished_spans() if "staff" in s.name][-1]
    assert format(s.context.trace_id, "032x") != tid  # a late action is not a member of the ended call's trace (D2) ...
    assert [format(l.context.trace_id, "032x") for l in s.links] == [tid]  # ... it links to it, after a restart too


def test_an_unknown_call_id_costs_no_row_decode(env, monkeypatch):
    app, c, exp, _ = env
    monkeypatch.setattr(type(app.state.store), "_calls", lambda *a, **k: 1 / 0)
    assert c.post(f"/calls/{'c' * 32}/end").status_code in (403, 404)


def test_without_a_tracer_provider_the_metadata_has_no_traceparent(tmp_path, monkeypatch):
    cap = Capture()
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    app = create_app(dispatcher=cap, audit_path=str(tmp_path / "audit.jsonl"))
    TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}).post("/calls")
    assert set(cap.metas[0]) == {"call_id", "worker_token", "resume", "channel"}


def test_forged_traceparent_without_bearer_is_ignored(env):
    app, c, exp, _ = env
    call = c.post("/calls").json()
    c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"], "traceparent": FORGED_TP})
    s = [s for s in exp.get_finished_spans() if s.name.endswith("/end")][0]
    assert format(s.context.trace_id, "032x") == app.state.calls[call["call_id"]]["trace_id"] != FORGED


@pytest.mark.parametrize("path", [f"/calls/{'a' * 32}/state", "/calls/not-hex/state", "/staff/calls", f"/staff/calls/{'a' * 32}"])
def test_without_a_stored_trace_a_header_is_never_adopted(env, path):
    _, c, exp, _ = env
    c.get(path, headers={"Authorization": "Bearer x", "X-Staff-Token": STAFF, "traceparent": FORGED_TP})
    assert all(s.parent is None and format(s.context.trace_id, "032x") != FORGED for s in exp.get_finished_spans())


def test_an_old_call_without_a_stored_trace_never_adopts_a_header(env):
    app, c, exp, _ = env
    call = c.post("/calls").json()
    app.state.calls[call["call_id"]]["trace_id"] = None
    c.post(f"/calls/{call['call_id']}/closed", headers={"Authorization": "Bearer x", "traceparent": FORGED_TP})
    assert [s for s in exp.get_finished_spans() if s.name.endswith("/closed")] == []  # no stored trace: no span at all


def test_the_sampled_flag_comes_from_the_creation_span(tmp_path, monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON
    seen = {}
    for name, sampler in (("on", ALWAYS_ON), ("off", ALWAYS_OFF)):
        exp, cap = InMemorySpanExporter(), Capture()
        provider = TracerProvider(sampler=sampler)
        provider.add_span_processor(SimpleSpanProcessor(exp))
        app = create_app(dispatcher=cap, audit_path=str(tmp_path / f"{name}.jsonl"), tracer_provider=provider,
                         state_db=str(tmp_path / f"{name}.db"))
        c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        call = c.post("/calls").json()
        c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
        seen[name] = (app.state.calls[call["call_id"]], cap.metas[0], len(exp.get_finished_spans()))
    stored, meta, n = seen["on"]
    assert stored["trace_id"] and meta["traceparent"].endswith("-01") and n == 2
    stored, meta, n = seen["off"]  # nothing was sampled: no stored trace, no traceparent for the worker, nothing exported
    assert stored["trace_id"] is None and stored["trace_span"] is None and "traceparent" not in meta and n == 0


def test_span_id_survives_a_restart(tmp_path):
    db = str(tmp_path / "s.db")
    s = Store(db)
    from tests.test_callstate_ended import call
    with s.tx():
        s.save_call(call("c1") | {"trace_id": "a" * 32, "trace_span": "b" * 16})
    assert Store(db).load_calls()["c1"]["trace_span"] == "b" * 16


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_old_schema_gains_trace_span(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT, "
                "worker_hash TEXT, record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT, "
                "caller_seen INT, created_at REAL, flow TEXT, transcript TEXT NOT NULL DEFAULT '[]', trace_id TEXT, "
                "ended_reason TEXT, ended_at REAL)")
    old.commit()
    old.close()
    s = Store(str(db))
    assert [r[1] for r in s.conn.execute("PRAGMA table_info(calls)")].count("trace_span") == 1


def test_an_anonymous_request_never_lands_a_span_in_the_calls_trace(env):  # mutation: parent chosen before the status must fail
    app, c, exp, _ = env
    call = c.post("/calls").json()
    tid = app.state.calls[call["call_id"]]["trace_id"]
    r = c.get(f"/calls/{call['call_id']}/state", headers={"traceparent": FORGED_TP})
    assert r.status_code in (401, 403)
    # not in the call's trace, and not exported as a stray root either: every exported span belongs to a call
    assert [s for s in exp.get_finished_spans() if s.name.endswith("/state")] == []
    assert {format(s.context.trace_id, "032x") for s in exp.get_finished_spans()} == {tid}


def test_an_authenticated_refusal_stays_in_the_calls_trace_but_a_wrong_call_token_does_not(env):
    app, c, exp, _ = env
    a, b = c.post("/calls").json(), c.post("/calls").json()
    cid, tid = a["call_id"], app.state.calls[a["call_id"]]["trace_id"]
    wk = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": "PA_first"}
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=wk).status_code == 200
    wrong = {"Authorization": f"Bearer {app.state.calls[b['call_id']]['worker_token']}"}
    assert c.patch(f"/calls/{cid}/transcript/99", json={"text": "x", "final": False}, headers=wk).status_code == 404  # authenticated, refused
    assert c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": a["keypad_token"]}).status_code == 200
    assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=wk).status_code == 409  # ended: 409
    assert c.get(f"/calls/{cid}/state", headers=wrong).status_code == 403  # a token of another call
    spans = exp.get_finished_spans()
    refused = [s for s in spans if s.attributes.get("http.response.status_code") in (404, 409) and s.attributes["http.route"].startswith("/calls/{call_id}/transcript")]
    assert len(refused) == 2 and all(format(s.context.trace_id, "032x") == tid for s in refused)
    assert [s for s in spans if s.attributes.get("http.response.status_code") == 403] == []  # a wrong-call token exports nothing


def test_every_exported_span_hangs_on_an_exported_span_of_its_own_trace(env):
    """Owner rule: every exported span belongs to a call, nothing dangling. A moment span (guard.verdict, escalation moves)
    hangs on the call's stored root span, never on a request's unexported scratch span."""
    app, c, exp, _ = env
    call = c.post("/calls").json()
    cid = call["call_id"]
    wk = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": "PA_first"}
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=wk).status_code == 200
    assert c.post(f"/calls/{cid}/guard_flag", json={"kind": "injection"}, headers=wk).status_code == 204
    c.post(f"/calls/{cid}/guard_flag", json={"kind": "injection"})  # no credential: exports nothing
    assert c.get(f"/staff/calls/{cid}", headers={"X-Staff-Token": STAFF}).status_code == 200
    assert c.get(f"/staff/calls/{cid}", headers={"X-Staff-Token": "x" * 40}).status_code == 403
    assert c.post(f"/staff/calls/{cid}/coach", headers={"X-Staff-Token": STAFF}).status_code == 422
    spans = exp.get_finished_spans()
    assert any(s.name == "guard.verdict" for s in spans)
    ids = {(s.context.trace_id, s.context.span_id) for s in spans}
    dangling = [s.name for s in spans if s.parent is not None and (s.parent.trace_id, s.parent.span_id) not in ids]
    assert dangling == []
    assert sum(1 for s in spans if s.name.startswith("callstate GET /staff")) == 0  # a staff read exports nothing, refused or not
    assert sum(1 for s in spans if s.name.startswith("callstate POST /staff")) == 1  # the action: a root linked to the call's


@pytest.mark.parametrize("path", ["/calls/" + "e" * 32 + "/state", "/staff/calls/" + "e" * 32, "/calls/nothex/state",
                                  "/calls/" + "e" * 32 + "/guard_flag"])
def test_a_request_for_no_stored_call_exports_nothing(env, path):
    """An unknown or malformed call id belongs to no call: no span, not even a throwaway root, with or without a staff token."""
    app, c, exp, _ = env
    for headers in ({}, {"X-Staff-Token": STAFF}):
        r = c.post(path, json={"kind": "injection"}, headers=headers) if path.endswith("guard_flag") else c.get(path, headers=headers)
        assert r.status_code >= 400
    assert exp.get_finished_spans() == ()


def test_escalation_moves_off_any_call_request_join_the_calls_trace_under_its_root(world, mem):
    """The tick runs on its own thread and the staff decline on a queue route: neither is a call request, yet every move
    belongs to the call. It hangs on the call's stored root span, never a standalone root with only the session id."""
    from tests.test_call_story import drive
    app, c, tmp_path = world
    cid = drive(app, c, tmp_path, escalate=True)
    tid, root = app.state.store.trace_of(cid)
    moves = [s for s in mem[1].get_finished_spans() if s.name.startswith("escalation.")]
    assert len(moves) >= 3
    assert [(format(s.context.trace_id, "032x"), s.parent and format(s.parent.span_id, "016x")) for s in moves] == [(tid, root)] * len(moves)


@pytest.mark.parametrize("trace_id", ["stored", None, "ab" * 16])  # kept; no stored trace; an old row with no root span id
def test_a_tick_move_hangs_on_the_stored_root_or_exports_nothing(world, mem, trace_id):
    from synapse import tracing
    app, c, _ = world
    call = c.post("/calls").json()
    cid, keypad = call["call_id"], {"X-Keypad-Token": call["keypad_token"]}
    wk = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": "PA_first"}
    staff = {"X-Staff-Token": "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE", "X-Staff-Id": "agent-0001"}
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=wk).status_code == 200
    assert c.post(f"/calls/{cid}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"}, headers=keypad).status_code == 200
    assert c.put("/staff/presence", json={"state": "ready"}, headers=staff).status_code == 200
    assert c.post(f"/calls/{cid}/escalate", json={"trigger": "caller_request", "reason": "asked_for_person"}, headers=wk).status_code == 200
    if trace_id != "stored":
        app.state.calls[cid].update(trace_id=trace_id, trace_span=None)
        app.state.store.conn.execute("UPDATE calls SET trace_id=?, trace_span=NULL WHERE id=?", (trace_id, cid))
    mem[1].clear()
    assert app.state.escalation.tick()  # a move happened, on no request
    tracing.emit_span("escalation.tick_row_failed", {"synapse.esc.id": "x"})  # no call at all
    got = [(s.name, format(s.context.trace_id, "032x"), s.parent and format(s.parent.span_id, "016x")) for s in mem[1].get_finished_spans()]
    if trace_id == "stored":
        tid, root = app.state.store.trace_of(cid)
        assert got and set(got) == {("escalation.move", tid, root)}
    else:
        assert got == []


def test_every_exported_span_of_a_driven_call_and_chat_belongs_to_a_stored_call_trace(world, mem, monkeypatch):
    """Owner rule: no dangling traces, everything points to a call or a chat. A voice call and a chat driven through the real
    call-state and memory apps: worker, keypad and staff routes, an escalation tick, a staff queue move, memory routes, an
    unauthenticated request, unknown ids, refused call creations (one after an outgoing call in its dispatch), and two
    old rows (one adoption loses a race, one root export raises). Every span is in a stored call trace with an exported
    parent (or is that call's one root), except a staff read: a root linked to the call's stored root (D2), never a span
    with only a session id. Every metric exemplar names an exported span."""
    import httpx
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.resources import Resource

    from synapse import otel, tracing
    from synapse.memory.app import HttpCallState, create_app as create_memory_app
    from tests.test_call_story import Dispatcher, drive
    app, c, tmp_path = world
    reader = InMemoryMetricReader()
    monkeypatch.setattr(otel, "_current", otel.Telemetry(Resource.create({}), reader, InMemoryLogRecordExporter()))
    monkeypatch.setattr(httpx.Client, "send", httpx.Client.send)  # restored after the test: the patch below is process-wide
    otel._patch_httpx()

    def to_callstate(request):  # memory's real client, answered by the real call-state app
        r = c.request(request.method, request.url.path, headers=dict(request.headers))
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": r.headers.get("content-type", "")})
    memory = TestClient(otel.instrument(create_memory_app(HttpCallState(url=ORIGIN, transport=httpx.MockTransport(to_callstate)),
                                                          str(tmp_path / "m.db"), tracer_provider=mem[0])))
    from knowledge_fakes import FakeEmbedder, count_words, drop_floor_for_fake_scores, write
    from synapse.knowledge import search
    from synapse.knowledge.app import HttpCallState as KnowledgeCallState, create_app as create_knowledge
    from synapse.knowledge.index import Index
    from synapse.knowledge.passages import load_corpus
    docs = tmp_path / "docs"
    docs.mkdir()
    write(docs, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs 15 pounds and arrives in two days.")
    monkeypatch.setattr(search, "METHOD", "fused")
    monkeypatch.setattr(search, "GATE_SIGNAL", "cosine_top")
    drop_floor_for_fake_scores(monkeypatch)
    knowledge = TestClient(create_knowledge(
        index=Index.build(load_corpus(docs, count_words), FakeEmbedder()), tracer_provider=mem[0], read_token="r" * 20, write_token="w" * 20,
        callstate=KnowledgeCallState(url=ORIGIN, transport=httpx.MockTransport(to_callstate))))
    stored, driven = {}, []
    for channel in ("voice", "chat"):
        cid = drive(app, c, tmp_path, channel=channel, escalate=True)
        wk = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": "PA_first"}
        assert memory.post(f"/calls/{cid}/memory", json={"kind": "summary", "text": "lost card"}, headers=wk).status_code == 200
        assert memory.get(f"/calls/{cid}/checkpoint", headers=wk).status_code == 403  # ended: an authenticated refusal
        assert memory.get(f"/calls/{cid}/checkpoint").status_code == 403  # no credential
        driven.append(cid)
        ask = {"call_id": cid, "query": "swift payment", "tier": "unverified"}
        assert knowledge.post("/search", json=ask, headers=wk).status_code == 403  # ended: refused, but the credential was good
        assert knowledge.post("/search", json=ask, headers={"Authorization": "Bearer x"}).status_code == 403  # no valid credential
        assert c.get(f"/staff/calls/{cid}", headers={"X-Staff-Token": "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"}).status_code == 200
        assert c.get(f"/calls/{cid}/state").status_code in (401, 403)
        stored[cid] = app.state.store.trace_of(cid)
    assert TestClient(app, base_url=ORIGIN, headers={"Origin": "http://evil.example"}).post("/calls").status_code == 403
    assert c.post("/calls", json={"to_number": "+15550000000"}).status_code == 503  # a line nobody serves

    handed = []

    def dispatch_fails(self, agent_name, room, metadata):  # an outgoing call (measured inside the creation span), then
        handed.append(json.loads(metadata))  # a failure that may still have reached a worker with this traceparent
        httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))).get("http://livekit/twirp")
        raise RuntimeError("dispatch")
    monkeypatch.setattr(Dispatcher, "dispatch", dispatch_fails)
    assert c.post("/calls").status_code == 502
    _, tid, sid, _ = handed[0]["traceparent"].split("-")
    stored[handed[0]["call_id"]] = (tid, sid)  # the row is gone; its root is what a worker would hang on
    monkeypatch.setattr(Dispatcher, "dispatch", lambda self, *a: None)
    created = [c.post("/calls").json() for _ in range(2)]
    first = {call["call_id"]: app.state.calls[call["call_id"]]["trace_span"] for call in created}  # exported before the row was made old
    raced, raising = (_old_row(app, c, call) for call in created)
    real_root, real_export, fired = tracing._call_root, tracing._TraceRequests._export_scratch, []

    def racing(stored_trace, call_id):  # the loser reads the old row, then another request adopts it first
        root = real_root(stored_trace, call_id)
        if call_id == raced[0] and not fired:
            fired.append(1)
            assert c.post(f"/calls/{raced[0]}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=raced[1]).status_code == 204
        return root
    monkeypatch.setattr(tracing, "_call_root", racing)
    assert c.post(f"/calls/{raced[0]}/guard_flag", json={"kind": "injection"}, headers=raced[1]).status_code == 204
    monkeypatch.setattr(tracing._TraceRequests, "_export_scratch",
                        lambda self, *a, **kw: 1 / 0 if tracing._ADOPT.get() else real_export(self, *a, **kw))
    assert c.post(f"/calls/{raising[0]}/guard_flag", json={"kind": "injection"}, headers=raising[1]).status_code == 204
    monkeypatch.setattr(tracing._TraceRequests, "_export_scratch", real_export)
    monkeypatch.setattr(tracing, "_call_root", real_root)
    assert c.post(f"/calls/{raising[0]}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=raising[1]).status_code == 204
    for cid, _ in (raced, raising):
        stored[cid] = app.state.store.trace_of(cid)
    unknown = "e" * 32
    assert c.get(f"/staff/calls/{unknown}", headers={"X-Staff-Token": "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"}).status_code == 404
    assert memory.get(f"/calls/{unknown}/checkpoint", headers={"Authorization": "Bearer x"}).status_code == 403
    spans = mem[1].get_finished_spans()
    by_trace = {tid: (cid, root) for cid, (tid, root) in stored.items()}
    ids = {(s.context.trace_id, s.context.span_id) for s in spans}
    assert [s.name for s in spans for link in s.links if (link.context.trace_id, link.context.span_id) not in ids] == []
    from synapse.control.service import jobs_from_events  # the observer's spans hang on the carrier the feed gives it
    feed = c.get("/staff/events?after=0&limit=500", headers={"X-Staff-Token": "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"}).json()["items"]
    carriers = [j.carrier for j in jobs_from_events(feed) if j.carrier]
    assert carriers
    for carrier in carriers:
        _, tid, sid, _ = carrier["traceparent"].split("-")
        assert (int(tid, 16), int(sid, 16)) in ids
    data = reader.get_metrics_data()
    marks = [(m.name, (e.trace_id, e.span_id)) for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics
             if m.name.startswith("http.") for p in m.data.data_points for e in p.exemplars]
    measured = {m.name for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics}
    assert {"http.server.request.duration", "http.client.request.duration"} <= measured
    assert "http.server.request.duration" in {n for n, _ in marks}
    assert [n for n, e in marks if e not in ids] == []
    names = {s.name for s in spans}
    assert {"memory POST /calls/{call_id}/memory", "memory GET /calls/{call_id}/checkpoint", "escalation.move"} <= names
    searches = [s for s in spans if s.name == "knowledge POST /search"]
    assert len(searches) == 2 and {s.attributes["langfuse.session.id"] for s in searches} == set(driven)  # one per call: the bad credential exports none
    for cid, (tid, root) in stored.items():  # one root per call, the one its row names: never a second one (an old row's
        # creation span, exported before this test made the row old, is the only other)
        assert [format(s.context.span_id, "016x") for s in _roots(spans, tid)] == [first[cid], root] if cid in first else [root]
    for s in spans:
        tid, sid = format(s.context.trace_id, "032x"), format(s.context.span_id, "016x")
        if tid in by_trace:
            cid, root = by_trace[tid]
            assert (s.parent is None and sid in (root, first.get(cid))) or (s.parent.trace_id, s.parent.span_id) in ids, s.name
        else:  # D2: a staff read is its own root, linked to the call's stored root
            assert s.name.startswith("callstate GET /staff/calls/") and s.parent is None, s.name
            [link] = s.links
            cid = s.attributes["langfuse.session.id"]
            assert (format(link.context.trace_id, "032x"), format(link.context.span_id, "016x")) == stored[cid]
        assert s.attributes.get("langfuse.session.id") == cid, s.name


def test_a_start_adoption_that_raises_never_stops_the_start(mem):
    from synapse import tracing

    def boom(*a):
        raise RuntimeError("export failed")
    tracing.adopt_live_roots(mem[0], "callstate", {"c1": None}, lambda _: ("a" * 32, None), boom)  # logged, not raised


def _log_trace_ids(stored, method, path, set_call=False):
    """Trace id a log line gets inside the middleware, for a handler that logs once (and maybe names its call)."""
    import logging
    from opentelemetry.sdk.trace import TracerProvider
    from synapse import tracing
    from synapse.logsetup import TraceIds
    seen = []

    class H(logging.Handler):
        def emit(self, r):
            seen.append(r.trace_id)
    h, log = H(), logging.getLogger("probe")
    h.addFilter(TraceIds())
    log.addHandler(h)
    log.setLevel(logging.INFO)

    async def inner(scope, receive, send):
        log.info("before")
        if set_call:
            tracing.set_call("c" * 32)
            log.info("after")
        await send({"type": "http.response.start", "status": 403, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def run():
        async def receive():
            return {"type": "http.request"}

        async def send(m):
            pass
        await tracing._TraceRequests(inner, "t", TracerProvider(), stored_trace=stored)(
            {"type": "http", "method": method, "path": path, "headers": []}, receive, send)
    try:
        import asyncio
        asyncio.run(run())
    finally:
        log.removeHandler(h)
    return seen


def test_a_refused_creation_logs_a_dash_until_the_call_is_named():
    assert _log_trace_ids(lambda c: None, "POST", "/calls") == ["-"]
    before, after = _log_trace_ids(lambda c: None, "POST", "/calls", set_call=True)
    assert before == "-" and len(after) == 32


def test_an_unauthenticated_request_for_an_unknown_call_logs_a_dash():
    assert _log_trace_ids(lambda c: None, "GET", f"/calls/{'a' * 32}/x") == ["-"]


def test_a_call_request_logs_the_stored_trace_id():
    tid = "0af7651916cd43dd8448eb211c80319c"
    assert _log_trace_ids(lambda c: (tid, "b7ad6b7169203331"), "GET", f"/calls/{'a' * 32}/x") == [tid]
