import pytest

from synapse.escalation import presence as p
from synapse.escalation.presence import HEARTBEAT_TTL
from synapse.escalation.model import Presence


def row(state="ready", reason=None, hb=100.0):
    return Presence(user="u", state=state, reason=reason, since=0.0, last_heartbeat=hb, last_idle_at=0.0,
                    skills=(), team="t", display_name="U", wrapup_until=None, wrapup_extended=False)


def test_agent_may_go_ready_not_ready_offline_only():
    assert p.valid_move("offline", None, "ready", None) is None
    assert p.valid_move("ready", None, "not_ready", "break") is None
    assert p.valid_move("ready", None, "offline", None) is None
    for to in ("reserved", "on_call", "wrap_up"):
        assert p.valid_move("ready", None, to, None)
    for r in ("missed_offer", "connection_lost"):
        assert p.valid_move("ready", None, "not_ready", r)


@pytest.mark.parametrize("cur", ["reserved", "on_call"])
def test_agent_cannot_leave_reserved_or_on_call(cur):
    assert p.valid_move(cur, None, "ready", None)
    assert p.valid_move(cur, None, "offline", None)


@pytest.mark.parametrize("reason", [None, "lunch"])
def test_not_ready_needs_a_listed_reason(reason):
    assert p.valid_move("ready", None, "not_ready", reason)


def test_heartbeat_silence_past_the_ttl_moves_ready_to_not_ready_connection_lost():
    before, after = 100.0 + HEARTBEAT_TTL - 0.1, 100.0 + HEARTBEAT_TTL + 0.1
    assert p.expire_heartbeat(row(), before) is None
    n = p.expire_heartbeat(row(), after)
    assert (n.state, n.reason, n.since) == ("not_ready", "connection_lost", after)
    assert p.expire_heartbeat(row("not_ready", "break"), after).reason == "connection_lost"
    assert p.expire_heartbeat(row("wrap_up"), after).state == "not_ready"
    assert p.expire_heartbeat(row("not_ready", "connection_lost"), 500.0) is None
    assert p.expire_heartbeat(row("offline"), 500.0) is None


@pytest.mark.parametrize("st", ["reserved", "on_call"])
def test_heartbeat_silence_leaves_reserved_and_on_call_alone(st):
    assert p.expire_heartbeat(row(st), 500.0) is None


def test_offline_is_not_signed_in_and_stale_heartbeat_is_not_signed_in():
    assert not p.signed_in(row("offline"), 101.0)
    assert not p.signed_in(row("ready"), 100.0 + HEARTBEAT_TTL + 0.1)
    assert p.signed_in(row("ready"), 100.0 + HEARTBEAT_TTL - 0.1)


def test_not_ready_counts_as_signed_in():
    assert p.signed_in(row("not_ready", "break"), 110.0)
