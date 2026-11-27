"""The per-peer caps (ADR 0097): live calls per peer key and new escalations per peer per hour, in the call limiter."""
from synapse.callstate.limits import ESCALATION_WINDOW, InMemoryCallLimiter, Refusal


def limiter(per_peer=3, escalations=3, max_clients=10000, max_seconds=1800.0, ceiling=1000):
    return InMemoryCallLimiter(1000, 60.0, 100, max_seconds, max_clients, 100, max_per_peer=per_peer,
                               escalations_per_hour=escalations, escalations_global_hour=ceiling)


def test_a_peer_at_its_live_call_cap_is_refused_and_other_peers_are_not():
    lim = limiter(per_peer=2, max_seconds=100.0)
    assert [lim.admit("gw", float(i), f"c{i}", peer="p1") for i in range(2)] == [None, None]
    assert lim.admit("gw", 2.0, "c2", peer="p1") == Refusal("peer_cap", 98.0)  # frees when its oldest call hits max_seconds
    assert lim.admit("gw", 2.0, "c3", peer="p2") is None
    assert lim.admit("gw", 2.0, "c4") is None  # no peer key: only today's per-client cap applies
    lim.release("c0")
    assert lim.admit("gw", 3.0, "c5", peer="p1") is None


def test_a_lapsed_call_frees_its_peer_slot_and_the_peer_table_empties():
    lim = limiter(per_peer=1, max_seconds=100.0)
    lim.admit("gw", 0.0, "c0", peer="p1")
    lim.mark_joined("c0")
    assert lim.admit("gw", 100.0, "c1", peer="p1") is None
    lim.release("c1")
    assert lim._per_peer == {} and lim._peer_of == {}


def test_a_refused_call_holds_no_peer_slot():
    lim = InMemoryCallLimiter(1000, 60.0, 1, 1800.0, 10000, 100, max_per_peer=1)
    lim.admit("gw", 0.0, "c0", peer="p1")
    assert lim.admit("gw", 0.0, "c1", peer="p2").reason == "concurrent_cap"
    lim.release("c0")
    assert lim.admit("gw", 1.0, "c2", peer="p2") is None
    assert lim._per_peer == {"p2": 1}


def test_escalations_count_per_peer_across_calls_and_the_hour_slides():
    lim = limiter(escalations=3)
    for i in range(3):
        lim.admit("gw", 0.0, f"c{i}", peer="p1")
    lim.admit("gw", 0.0, "other", peer="p2")
    assert [lim.admit_escalation("c0", 0.0), lim.admit_escalation("c1", 10.0), lim.admit_escalation("c2", 20.0)] == [None] * 3
    assert lim.admit_escalation("c0", 30.0) == Refusal("escalation_cap", ESCALATION_WINDOW - 30.0)  # the first leaves at 3600
    assert lim.admit_escalation("other", 30.0) is None  # another peer is counted apart
    assert lim.admit_escalation("c1", ESCALATION_WINDOW - 0.1) is not None
    assert lim.admit_escalation("c1", ESCALATION_WINDOW) is None
    assert lim.admit_escalation("c2", ESCALATION_WINDOW).reason == "escalation_cap"  # 10, 20 and 3600 are in the hour


def test_a_refused_escalation_does_not_count():
    lim = limiter(escalations=1)
    lim.admit("gw", 0.0, "c0", peer="p1")
    lim.admit_escalation("c0", 0.0)
    for t in (100.0, 2000.0, 3599.0):
        assert lim.admit_escalation("c0", t) is not None
    assert lim.admit_escalation("c0", ESCALATION_WINDOW) is None


def test_a_call_without_a_peer_key_is_counted_on_its_own_not_with_its_client():
    lim = limiter(escalations=1)
    lim.admit("gw", 0.0, "c0")
    lim.admit("gw", 0.0, "c1")
    assert lim.admit_escalation("c0", 0.0) is None
    assert lim.admit_escalation("c0", 1.0).reason == "escalation_cap"
    assert lim.admit_escalation("c1", 1.0) is None  # the gateway address is shared by everyone: never one bucket


def test_the_peer_count_outlives_the_call():
    lim = limiter(escalations=1)
    lim.admit("gw", 0.0, "c0", peer="p1")
    lim.admit_escalation("c0", 0.0)
    lim.release("c0")
    lim.admit("gw", 1.0, "c1", peer="p1")
    assert lim.admit_escalation("c1", 1.0).reason == "escalation_cap"  # a new call from the same peer starts no new hour


def test_a_full_escalation_table_sends_new_peers_to_one_shared_overflow_bucket():
    lim = limiter(escalations=2, max_clients=2)
    for i in range(6):
        lim.admit("gw", 0.0, f"c{i}", peer=f"p{i}")
    assert [lim.admit_escalation(f"c{i}", 0.0) for i in range(4)] == [None] * 4  # p2 and p3 share the overflow bucket
    assert lim.admit_escalation("c4", 0.0).reason == "escalation_cap"
    assert lim.admit_escalation("c0", 0.0) is None  # a known peer is unaffected
    assert len(lim._escalations) == 3


def test_idle_escalation_state_is_dropped():
    lim = limiter()
    for i in range(20):
        lim.admit("gw", 0.0, f"c{i}", peer=f"p{i}")
        lim.admit_escalation(f"c{i}", 0.0)
    lim.admit("gw", ESCALATION_WINDOW, "late", peer="q")
    lim.admit_escalation("late", ESCALATION_WINDOW)
    assert len(lim._escalations) == 1


def test_clear_forgets_the_peer_tables():
    lim = limiter()
    lim.admit("gw", 0.0, "c0", peer="p1")
    lim.admit_escalation("c0", 0.0)
    lim.clear()
    assert lim._per_peer == lim._peer_of == lim._escalations == {} and not lim._global


def test_the_global_ceiling_stops_new_escalations_across_every_peer_and_the_hour_slides():
    lim = limiter(escalations=1, ceiling=3)
    for i in range(5):
        lim.admit("gw", 0.0, f"c{i}", peer=f"p{i}")
    assert [lim.admit_escalation(f"c{i}", float(i)) for i in range(3)] == [None] * 3
    assert lim.admit_escalation("c3", 3.0) == Refusal("escalation_ceiling", ESCALATION_WINDOW - 3.0)  # a fresh peer, refused by the ceiling
    assert lim.admit_escalation("c3", ESCALATION_WINDOW) is None  # the first one has left the hour


def test_the_per_peer_bound_is_asked_first_and_its_refusal_does_not_burn_the_global_budget():
    lim = limiter(escalations=1, ceiling=2)
    lim.admit("gw", 0.0, "a", peer="flooder")
    lim.admit("gw", 0.0, "b", peer="other")
    assert lim.admit_escalation("a", 0.0) is None
    for t in range(1, 50):
        assert lim.admit_escalation("a", float(t)).reason == "escalation_cap"  # the peer's own bound, not the ceiling
    assert lim.admit_escalation("b", 60.0) is None  # the 49 refusals took nothing from the ceiling


def test_a_ceiling_refusal_does_not_count_against_the_peer():
    lim = limiter(escalations=2, ceiling=1)
    lim.admit("gw", 0.0, "a", peer="p1")
    lim.admit("gw", 0.0, "b", peer="p2")
    assert lim.admit_escalation("a", 0.0) is None
    for t in range(1, 5):
        assert lim.admit_escalation("b", float(t)).reason == "escalation_ceiling"
    lim._global.clear()
    lim.escalations_global_hour = 10  # the ceiling frees up: p2 still has both of its own
    assert [lim.admit_escalation("b", 10.0), lim.admit_escalation("b", 11.0)] == [None, None]


def test_without_peer_keys_one_flooder_with_many_calls_is_stopped_by_the_ceiling():
    lim = limiter(escalations=10, ceiling=5)
    got = []
    for i in range(20):
        lim.admit("gw", float(i), f"c{i}")  # no peer key: every call counts on its own id
        got.append(lim.admit_escalation(f"c{i}", float(i)))
    assert got[:5] == [None] * 5 and all(r.reason == "escalation_ceiling" for r in got[5:])


def test_a_peer_over_its_own_bound_is_refused_by_that_bound_even_when_the_ceiling_is_full_too():
    lim = limiter(escalations=1, ceiling=1)
    lim.admit("gw", 0.0, "a", peer="p1")
    lim.admit_escalation("a", 0.0)
    assert lim.admit_escalation("a", 1.0).reason == "escalation_cap"  # per-peer first, then global
