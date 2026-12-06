"""Call-state under racing threads: each test parks one thread at the race window (Events, monkeypatched hooks) and
checks the shared state the other thread leaves. A bounded wait marks where the fixed code blocks on the app lock."""
import json
import threading

import pytest

import synapse.callstate.app as cs_app
from test_callstate_store import client, make_app, mk

T = 5  # seconds: the longest any wait here may take before the test fails instead of hanging


class Park:
    """Blocks the armed thread once at the hook: `parked` is set when it arrives, it goes on at `go`."""

    def __init__(self):
        self.parked, self.go, self.thread = threading.Event(), threading.Event(), None

    def __call__(self):
        if self.thread is threading.current_thread():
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
