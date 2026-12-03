"""Every fixed reason the flow, hold, transcript and staff-reload code writes is registered."""
import pytest

from synapse.audit import reasons

FLOW = ("graph_mismatch", "agent_mismatch", "event_refused", "transition_limit", "hold_limit",  # POST /flow/hold
        "unknown_step", "event_not_in_step", "not_due", "too_many_transitions",  # the machine's refusals
        "not a worker event", "stale position", "line unavailable", "stored flow failed verification",
        "lock busy", "reloaded", "no flow", "caller sid mismatch", "not the current step", "invalid query", "staff access unavailable", "forbidden", "new participant; verification dropped", "caller not joined", "caller sid required", "reverify", "caller away")


@pytest.mark.parametrize("reason", FLOW)
def test_registered(reason):
    assert reasons.registered(reason)


def test_hold_reasons_match_the_route():
    from synapse.callstate.flowstate import HOLD_REASONS
    assert all(reasons.registered(r) for r in HOLD_REASONS)
