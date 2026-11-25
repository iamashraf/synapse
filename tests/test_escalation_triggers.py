"""T8 triggers in call-state: hop limit and account lock open an escalation; the original answer never changes.
Flag (piece 9 /interventions) and the 8c knowledge worker are not in this tree."""
import pytest

from tests.test_callstate import handoff, verify, worker
from tests.test_staff_escalation import World


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def new(w, ready=True):
    if ready:
        w.ready()
    call = w.c.post("/calls").json()
    call = {**call, "worker_token": w.app.state.calls[call["call_id"]]["worker_token"]}
    w.c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=worker(call))  # the first participant is recorded before anything else works
    return call


def open_esc(w, call):
    return w.app.state.escalation.store.open_escalation_of(call["call_id"])


def test_hop_limit_refusal_opens_one_escalation_and_still_answers_403(w):
    call = new(w)
    w.app.state.calls[call["call_id"]]["record"].hops = 6
    r = handoff(w.c, call, "lost_card")
    assert r.status_code == 403 and "hop limit reached" in r.text
    e = open_esc(w, call)
    assert e and e.trigger == "hop_limit" and e.reason == "hop_limit"
    assert handoff(w.c, call, "lost_card").status_code == 403
    assert open_esc(w, call).eid == e.eid


def test_third_wrong_pin_locks_and_opens_one_escalation_first_two_open_nothing(w):
    call = new(w)
    for _ in range(2):
        assert verify(w.c, call, pin="0000").status_code == 401
        assert open_esc(w, call) is None
    assert verify(w.c, call, pin="0000").status_code == 401
    e = open_esc(w, call)
    assert e and e.trigger == "account_locked" and e.priority == "normal"
    assert verify(w.c, call, pin="4821").status_code == 403  # locked now; not a new trigger
    assert open_esc(w, call).eid == e.eid


def test_third_wrong_pin_on_an_unknown_id_opens_the_same_escalation(w):
    """No account oracle: a queue event after the third miss must not tell a real id from an invented one."""
    call = new(w)
    for _ in range(2):
        assert verify(w.c, call, pin="0000", cid="C9999").status_code == 401
        assert open_esc(w, call) is None
    assert verify(w.c, call, pin="0000", cid="C9999").status_code == 401
    e = open_esc(w, call)
    assert e and e.trigger == "account_locked" and e.priority == "normal"
    assert verify(w.c, call, pin="0000", cid="C9999").status_code == 401
    assert open_esc(w, call).eid == e.eid


def test_an_engine_failure_never_changes_the_original_answer(w, monkeypatch):
    call = new(w)
    w.app.state.calls[call["call_id"]]["record"].hops = 6

    def boom(*a, **k):
        raise RuntimeError("engine down")
    monkeypatch.setattr(w.app.state.escalation, "trigger", boom)
    assert handoff(w.c, call, "lost_card").status_code == 403


def test_flag_off_the_hooks_do_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, humans=False)
    call = new(w, ready=False)
    w.app.state.calls[call["call_id"]]["record"].hops = 6
    assert handoff(w.c, call, "lost_card").status_code == 403
    assert not hasattr(w.app.state, "escalation")
