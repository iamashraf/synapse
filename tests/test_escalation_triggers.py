"""T8 triggers in call-state: hop limit and account lock open an escalation; the original answer never changes.
Flag (piece 9 /interventions) and the 8c knowledge worker are not in this tree."""
import json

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
    assert verify(w.c, call, pin="4821").status_code == 401  # locked now; not a new trigger
    assert open_esc(w, call).eid == e.eid


def _world(tmp_path, monkeypatch, name):
    (tmp_path / name).mkdir()
    monkeypatch.setenv("STATE_DB", str(tmp_path / name / "state.db"))  # a bank of its own: the lock counters of one run never leak into the next
    return World(tmp_path / name, monkeypatch)


def _miss(w, call, cid):
    """One keypad miss as the customer's gateway would show it: wrong PIN, unknown id and locked answer are one class."""
    r = verify(w.c, call, pin="0000", cid=cid)
    assert (r.status_code, r.json()["detail"]) == (401, "verification failed")
    return ("wrong_pin", {k: v for k, v in r.headers.items() if k in ("content-type", "www-authenticate")})


def _seen(w, call, r):
    e = open_esc(w, call)
    return (r, e is not None, e and (e.state, e.trigger, e.reason, e.priority, e.kind))


def _run(tmp_path, monkeypatch, name, ids, primer=0):
    """Misses `ids` in order on a new call after `primer` misses of C1001 on another one; the customer-visible view after each."""
    w = _world(tmp_path, monkeypatch, name)
    if primer:
        old = new(w)
        for _ in range(primer):
            _miss(w, old, "C1001")
    call = new(w)
    seen = [_seen(w, call, _miss(w, call, cid)) for cid in ids]
    return seen, open_esc(w, call)


KINDS = {"known": ([("C1001",) * 3], 0), "unknown": ([("C9999",) * 3], 0), "locked": ([("C1001",) * 3], 3), "earlier": ([("C1001",) * 3], 2)}


def test_the_customer_sees_the_same_at_every_miss_whatever_the_id(tmp_path, monkeypatch):
    """Probe 3 and 2: a known id with earlier failures, a locked id and an invented id are one customer-visible story."""
    runs = {k: _run(tmp_path, monkeypatch, k, v[0][0], v[1]) for k, v in KINDS.items()}
    views = {k: [x for x in r[0]] for k, r in runs.items()}
    first = views["known"]
    assert [x[1] for x in first] == [False, False, True]  # nothing before the third miss, one escalation at it
    assert all(v == first for v in views.values()), views


def test_mixed_ids_on_one_call_count_one_counter(tmp_path, monkeypatch):
    """Probe 1: two invented ids, then a candidate: the third miss escalates whatever the candidate is."""
    runs = {"invented": _run(tmp_path, monkeypatch, "i", ("C9990", "C9991", "C9992")),
            "known": _run(tmp_path, monkeypatch, "k", ("C9990", "C9991", "C1001")),
            "locked": _run(tmp_path, monkeypatch, "l", ("C9990", "C9991", "C1001"), primer=3)}
    assert runs["invented"][0] == runs["known"][0] == runs["locked"][0]
    assert [x[1] for x in runs["known"][0]] == [False, False, True]


def test_staff_alone_learn_the_class_and_never_the_typed_id(tmp_path, monkeypatch):
    got = {k: _run(tmp_path, monkeypatch, k, ids, primer)[1].attachment for k, (ids, primer) in
           {"real": (("C1001",) * 3, 0), "invented": (("C9999",) * 3, 0), "locked": (("C1001",) * 3, 3)}.items()}
    assert got == {"real": {"keypad_misses": "id verified"}, "invented": {"keypad_misses": "id not verified"},
                   "locked": {"keypad_misses": "account locked"}}
    assert "9999" not in json.dumps(got)


def _chat_call(w, channel="chat"):
    call = w.c.post("/calls", json={"channel": "chat"}).json()
    call = {**call, "worker_token": w.app.state.calls[call["call_id"]]["worker_token"]}
    w.app.state.calls[call["call_id"]]["channel"] = channel  # chat+voice is made by the voice-leg route, which needs LiveKit
    w.c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=worker(call))
    return call


@pytest.mark.parametrize("channel,kind", [("chat", "chat"), ("chat+voice", "voice")])
def test_a_keypad_escalation_has_the_kind_of_its_call_and_accept_follows_it(tmp_path, monkeypatch, channel, kind):
    """chat+voice is voice, as the manual escalate route treats it: a room exists once the voice leg is up."""
    w = _world(tmp_path, monkeypatch, "k" + channel[-1])
    w.ready()
    call = _chat_call(w, channel)
    for _ in range(3):
        _miss(w, call, "C9999")
    e = open_esc(w, call)
    assert e.kind == kind
    w.app.state.escalation.tick()
    r = w.c.post(f"/staff/escalations/{e.eid}/accept", headers=w.h())
    assert r.status_code == 200 and r.json()["kind"] == kind
    assert (r.json()["token"] is None) == (kind == "chat")  # no LiveKit token for a chat caller


def test_a_keypad_escalation_on_a_voice_call_is_voice(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch, "kv")
    call = new(w)
    for _ in range(3):
        _miss(w, call, "C9999")
    assert open_esc(w, call).kind == "voice"


@pytest.mark.parametrize("cid,primer", [("C9999", 0), ("C1001", 3)])
def test_a_restart_keeps_the_miss_count_and_the_third_miss_escalates(tmp_path, monkeypatch, cid, primer):
    """A real app on the same state file: the count survives, for an invented id and for a locked one."""
    w = _world(tmp_path, monkeypatch, "r")
    if primer:
        old = new(w)
        for _ in range(primer):
            _miss(w, old, cid)
    call = new(w)
    for _ in range(2):
        _miss(w, call, cid)
    w2 = World(tmp_path / "r", monkeypatch)  # the same STATE_DB: call-state restarted
    assert w2.app.state.calls[call["call_id"]]["keypad_misses"] == 2
    assert open_esc(w2, call) is None
    _miss(w2, call, cid)
    assert open_esc(w2, call) is not None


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
