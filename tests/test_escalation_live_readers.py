"""Who may follow a call live (the console's /api/calls/{id}/live for agents): the agent an open offer rings and the
agent who holds an accepted row; nobody for a queued, declined, rung-out, handed-back or transferred-away row."""
import sqlite3

import pytest

from synapse.escalation.store import EscalationStore


def store(tmp_path, *rows):
    conn = sqlite3.connect(tmp_path / "e.db")
    s = EscalationStore(conn)
    for eid, state, offered, owner in rows:
        conn.execute("INSERT INTO escalations(eid, call_id, state, offered_to, owner) VALUES(?, 'c1', ?, ?, ?)", (eid, state, offered, owner))
    conn.commit()
    return s


@pytest.mark.parametrize("state,offered,owner,readers", [
    ("queued", None, None, []),
    ("offered", "ann", None, ["ann"]),       # from the moment it is offered (owner ruling)
    ("offered", None, None, []),
    ("connecting", None, "ann", ["ann"]),
    ("live", None, "ann", ["ann"]),
    ("live", "bob", "ann", ["ann"]),         # a stale offered_to on a held row reads nothing
    ("returned", None, "ann", []),           # handed back: the old owner is not a reader
    ("closed", None, "ann", []),
    ("unstaffed", "ann", None, []),
])
def test_one_row(tmp_path, state, offered, owner, readers):
    assert store(tmp_path, ("e1", state, offered, owner)).live_readers_of("c1") == readers


def test_a_re_offer_to_another_agent_drops_the_first(tmp_path):
    s = store(tmp_path, ("e1", "returned", None, "ann"), ("e2", "offered", "bob", None))
    assert s.live_readers_of("c1") == ["bob"] and s.live_readers_of("c2") == []


def test_the_staff_detail_carries_it_for_the_console_only(tmp_path, monkeypatch):
    from tests.test_callstate_staff_wiring import H, build, new
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    assert c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["live_readers"] == []


def test_through_the_engine_offer_accept_hand_back_and_decline(tmp_path, monkeypatch):
    from test_staff_escalation import CALL, World
    w = World(tmp_path, monkeypatch)
    readers = lambda: w.app.state.escalation.store.live_readers_of(CALL)  # noqa: E731
    eid = w.offer()
    assert readers() == ["ann"]  # offered: ann may follow before she accepts
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    w.app.state.escalation.track_seen(CALL)
    assert readers() == ["ann"]  # held
    assert w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h()).status_code == 200
    assert readers() == []  # handed back: the stream is revoked on its next check


def test_through_the_engine_a_decline_drops_the_reader(tmp_path, monkeypatch):
    from test_staff_escalation import CALL, World
    w = World(tmp_path, monkeypatch)
    eid = w.offer()
    assert w.c.post(f"/staff/escalations/{eid}/decline", headers=w.h()).json()["state"] == "queued"
    assert w.app.state.escalation.store.live_readers_of(CALL) == []
