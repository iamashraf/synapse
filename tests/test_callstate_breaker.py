"""The per-connector circuit breaker in call-state: what opens it, the half-open probe, grants, and the gate and report routes."""
import asyncio
import threading

import pytest

from synapse.callstate.breaker import Breaker
from test_callstate_connector_gate import REQ, call, gate, on_flow

K = "connector:crm"
GRANT = {"ok": True, "customer": "C1001"}  # a customer_data connector's grant names the verified caller


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def fresh():
    c = Clock()
    return c, Breaker(c)


def report(b, ok, call_id="c1", key=K):
    assert b.allow(key, call_id) is not None
    return b.record(key, call_id, ok)


def open_it(b, c, calls=("c1", "c2")):
    for i in range(5):
        c.t += 1
        report(b, False, calls[i % len(calls)])
    assert b.state(K) == "open"


def test_five_failures_within_a_minute_from_two_calls_open_it_and_it_refuses():
    c, b = fresh()
    changes = [report(b, False, f"c{i % 2}")[1] for i in range(5)]
    assert changes == [None] * 4 + ["opened"] and b.state(K) == "open" and b.allow(K, "c3") is None


def test_cancelled_calls_never_open_it_and_never_count_as_failures():  # a caller barge-in cancels the tool, not the host failing
    c, b = fresh()
    for i in range(10):
        assert b.allow(K, f"c{i % 2}") is not None
        assert b.record(K, f"c{i % 2}", False, cancelled=True) == (True, None)
    assert b.state(K) == "closed" and b.recent(60) == (0, 0)
    changes = [report(b, False, f"c{i % 2}")[1] for i in range(5)]  # the streak starts from nothing
    assert changes == [None] * 4 + ["opened"]


def test_a_cancelled_probe_frees_its_slot_and_decides_nothing():
    c, b = fresh()
    open_it(b, c)
    c.t += 30
    assert b.allow(K, "p1") == "probe"
    assert b.record(K, "p1", False, cancelled=True) == (True, None) and b.state(K) == "half_open"
    assert b.allow(K, "p2") == "probe"  # the next call probes at once, not after another 30 s


def test_a_cancelled_report_still_needs_a_grant():
    c, b = fresh()
    assert b.record(K, "c1", False, cancelled=True) == (False, None)


def test_one_call_alone_never_opens_it():  # the per-call cap (5) equals the threshold: one caller must not pause it for everyone
    c, b = fresh()
    for _ in range(8):
        report(b, False, "c1")
    assert b.state(K) == "closed"
    report(b, False, "c2")
    assert b.state(K) == "open"


def test_a_failed_probe_from_a_call_that_tripped_it_does_not_reopen_it():
    c, b = fresh()
    open_it(b, c)
    c.t += 30
    assert b.allow(K, "c1") == "probe" and b.record(K, "c1", False) == (True, None) and b.state(K) == "half_open"
    assert b.allow(K, "c3") == "probe" and b.record(K, "c3", False) == (True, "opened")  # another call's failed probe does


def test_an_ok_resets_the_streak():
    c, b = fresh()
    for _ in range(4):
        report(b, False)
    report(b, True)
    for _ in range(4):
        report(b, False)
    assert b.state(K) == "closed"


def test_failures_spread_over_more_than_a_minute_stay_closed():
    c, b = fresh()
    for _ in range(5):
        report(b, False)
        c.t += 16
    assert b.state(K) == "closed"


def test_after_30s_one_probe_goes_and_a_second_is_refused_and_the_probe_decides():
    c, b = fresh()
    open_it(b, c)
    c.t += 30
    assert b.state(K) == "half_open" and b.allow(K, "p1") == "probe" and b.allow(K, "p2") is None
    assert b.record(K, "p1", True) == (True, "closed") and b.state(K) == "closed"
    open_it(b, c)
    c.t += 30
    assert b.allow(K, "p1") == "probe" and b.record(K, "p1", False) == (True, "opened") and b.state(K) == "open"


def test_a_probe_with_no_report_frees_its_slot_after_another_30s():  # Review Focus 1
    c, b = fresh()
    open_it(b, c)
    c.t += 30
    assert b.allow(K, "p1") == "probe"
    c.t += 29
    assert b.allow(K, "p2") is None
    c.t += 1
    assert b.allow(K, "p2") == "probe" and b.record(K, "p2", True) == (True, "closed")


def test_only_the_probe_moves_half_open_a_late_ok_from_before_it_opened_does_not():
    c, b = fresh()
    assert b.allow(K, "late") == "closed"  # granted before the breaker opened, its fetch still running
    open_it(b, c)
    c.t += 30
    assert b.allow(K, "p1") == "probe"
    assert b.record(K, "late", True) == (True, None) and b.state(K) == "half_open"


def test_a_report_needs_a_grant_and_counts_once():
    c, b = fresh()
    assert b.record(K, "c1", False) == (False, None)  # never allowed
    b.allow(K, "c1")
    assert b.record(K, "c1", False)[0] and b.record(K, "c1", False) == (False, None)  # a repeated post counts once
    for _ in range(10):
        b.record(K, "rogue", False)
    assert b.state(K) == "closed"


def test_grants_expire():
    c, b = fresh()
    b.allow(K, "c1")
    c.t += 121
    assert b.record(K, "c1", False) == (False, None)


def test_each_report_uses_up_its_own_gate_by_request_id():  # two tool calls of one call: a cancel never spends the other's grant
    c, b = fresh()
    assert b.allow(K, "c1", "a") == "closed" and b.allow(K, "c1", "b") == "closed"
    assert b.record(K, "c1", False, True, "x") == (False, None)  # a gate that never reached call-state: nothing to release
    assert b.record(K, "c1", False, True, "b") == (True, None)
    assert b.record(K, "c1", True, req="a") == (True, None) and b.record(K, "c1", True, req="a") == (False, None)


def test_a_cancel_from_another_request_of_the_probing_call_keeps_the_probe():
    c, b = fresh()
    open_it(b, c)
    c.t += 31
    assert b.allow(K, "c1", "a") == "probe"
    assert b.record(K, "c1", False, True, "b") == (False, None) and b.allow(K, "c3") is None  # still the probe's slot
    assert b.record(K, "c1", False, True, "a") == (True, None) and b.allow(K, "c3") == "probe"


def test_keys_are_independent():
    c, b = fresh()
    open_it(b, c)
    assert b.allow("connector:other", "c1") == "closed" and b.states() == {K: "open", "connector:other": "closed"}


# --- the routes

def post_result(h, outcome, tool="lookup_crm", req=REQ):
    return h.runner.run(h._real_client._http.post(f"/calls/{h.call_id}/action/connector_result", json={"tool": tool, "outcome": outcome, "req": req}))


def breaker_rows(h):
    return [r["reason"] for r in h.audit() if r["action"] == "tool.breaker"]


@pytest.fixture
def h(tmp_path, monkeypatch):
    return on_flow(tmp_path, monkeypatch)  # the real default cap (5)


def trip(h):
    """One failure from another call, then four from this one: two calls, so the breaker may open; this call spends 4 of its 5."""
    b = h.app.state.breaker
    b.allow(K, "other")
    b.record(K, "other", False)
    for _ in range(4):
        assert gate(h) == GRANT
        assert post_result(h, "unavailable").status_code == 200


def test_five_unavailable_reports_open_it_and_the_gate_refuses_without_spending_the_cap(h):
    trip(h)
    spent = call(h)["connector_calls"]
    assert gate(h) == {"refused": "breaker open", "code": "tool_breaker_open"} and call(h)["connector_calls"] == spent
    assert breaker_rows(h) == ["breaker opened"]
    assert [r["reason"] for r in h.audit() if r["action"] == "tool.connector_call" and r["outcome"] == "refused"][-1] == "breaker open"


def test_the_probe_is_audited_and_its_ok_closes_it(h):
    trip(h)
    h.app.state.breaker.clock = lambda t=h.app.state.breaker.clock(): t + 31
    assert gate(h) == GRANT and h.app.state.breaker.allow(K, "another") is None  # one probe (this call's cap is now spent)
    assert post_result(h, "ok").status_code == 200
    assert breaker_rows(h) == ["breaker opened", "breaker half open", "breaker closed"] and h.app.state.breaker.state(K) == "closed"


def test_a_report_with_no_grant_or_an_unknown_tool_is_refused(h):
    assert post_result(h, "unavailable").status_code == 403
    gate(h)
    assert post_result(h, "unavailable", tool="nope").status_code == 403
    assert post_result(h, "maybe").status_code == 422


def test_a_cancel_with_no_grant_releases_nothing_and_writes_no_row(h):  # the worker's gate answer was lost before call-state saw it
    rows = lambda: [r for r in h.audit() if r["action"] == "tool.connector_result"]  # noqa: E731
    assert post_result(h, "cancelled", req="1" * 32).status_code == 200 and rows() == []
    assert post_result(h, "unavailable", req="1" * 32).status_code == 403 and [r["reason"] for r in rows()] == ["not found"]
    assert post_result(h, "cancelled", req="nope").status_code == 422


@pytest.mark.parametrize("route", ["connector_call", "connector_result"])
def test_a_call_purged_after_the_token_check_is_a_404_not_a_500(h, monkeypatch, route):
    d, real = h.app.state.decider, h.app.state.decider.subject

    def subject(*a, **kw):  # the call ends and is purged between the token check and the route's own read
        h.app.state.calls.pop(h.call_id, None)
        return real(*a, **kw)
    monkeypatch.setattr(d, "subject", subject)
    body = {"tool": "lookup_crm", "req": REQ, **({"outcome": "ok"} if route == "connector_result" else {})}
    assert h.runner.run(h._real_client._http.post(f"/calls/{h.call_id}/action/{route}", json=body)).status_code == 404


def test_a_cancelled_report_is_accepted_and_moves_nothing(h):
    b = h.app.state.breaker
    b.allow(K, "other")
    b.record(K, "other", False)
    for outcome in ("unavailable", "unavailable", "unavailable", "cancelled", "cancelled"):  # 4 failures in all: one more would open it
        assert gate(h) == GRANT and post_result(h, outcome).status_code == 200
    assert b.state(K) == "closed" and breaker_rows(h) == []


def test_the_cap_is_checked_before_the_probe_slot_is_taken(h, monkeypatch):
    trip(h)
    h.app.state.breaker.clock = lambda t=h.app.state.breaker.clock(): t + 31
    call(h)["connector_calls"] = 5
    assert gate(h) == {"refused": "call cap reached", "code": "tool_cap"}
    call(h)["connector_calls"] = 0
    assert gate(h) == GRANT  # the slot was not burnt by the capped call


def test_the_staff_read_lists_each_breaker_and_needs_the_staff_token(tmp_path, monkeypatch):
    staff = "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"
    (tmp_path / "staff").write_text(staff + "\n")
    (tmp_path / "staff").chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(tmp_path / "staff"))
    h = on_flow(tmp_path, monkeypatch)
    trip(h)
    read = lambda tok: h.runner.run(h.http.get("/staff/connectors/breakers", headers={"X-Staff-Token": tok}))  # noqa: E731
    assert read(staff).json() == {"breakers": {"connector:crm": "open"}}
    assert read("x" * 35).status_code in (401, 403)


def test_a_report_records_and_audits_under_the_call_state_lock(h):
    # audit() reads the lock-guarded deferred and moved: a report done outside the lock could put its row in another call's batch
    lock, seen = h.app.state.lock, []
    real = h.app.state.breaker.record

    def record(*a, **kw):
        seen.append(lock._is_owned())
        return real(*a, **kw)
    h.app.state.breaker.record = record
    gate(h)
    assert post_result(h, "ok").status_code == 200 and seen == [True]


def test_tool_connector_uses_the_same_export_age_rule_as_owner_need(tmp_path, monkeypatch):
    import json
    import time
    from synapse.callstate.app import tool_connector
    f = tmp_path / "export.json"
    monkeypatch.setenv("TOOLS_EXPORT", str(f))
    for age, want in ((0, "crm"), (121, None), (-60, None)):  # fresh; a dead console's; from the future
        f.write_text(json.dumps({"exported_at": time.time() - age, "tools": [{"name": "lookup_crm", "connector": "crm"}]}))
        assert tool_connector("lookup_crm") == want


# --- concurrency and cancellation

def test_exactly_one_probe_is_granted_under_parallel_callers():
    c, b = fresh()
    open_it(b, c)
    c.t += 31
    n = 32
    start, got = threading.Barrier(n), []

    def ask(i):
        start.wait()  # every caller asks at once
        got.append(b.allow(K, f"p{i}", f"{i:032x}"))
    ts = [threading.Thread(target=ask, args=(i,)) for i in range(n)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert got.count("probe") == 1 and got.count(None) == n - 1


def test_parallel_gates_never_pass_the_cap_and_their_cancels_leave_no_grant(h):
    reqs = [f"{i:032x}" for i in range(12)]

    async def burst():
        return await asyncio.gather(*[h._real_client.connector_call("lookup_crm", "strong_verified", r) for r in reqs])
    out = h.runner.run(burst())
    assert sum("refused" not in o for o in out) == 5 and call(h)["connector_calls"] == 5
    assert all(post_result(h, "cancelled", req=r).status_code == 200 for r in reqs)  # granted or not: released, unaudited
    assert h.app.state.breaker._grants == {}


@pytest.mark.parametrize("point", ["before_the_gate_lands", "after_the_gate_granted", "during_the_fetch"])
def test_a_cancel_at_each_await_point_leaves_no_grant_and_frees_the_probe(h, point):
    from synapse.workers import connector_tools
    trip(h)  # open; this call has one gate left under the cap
    b = h.app.state.breaker
    b.clock = lambda t=b.clock(): t + 31  # half open: the next gate is the probe
    rt = connector_tools.from_env(client=h._real_client)
    real = h._real_client

    async def go():
        reached, never = asyncio.Event(), asyncio.Event()

        class Client:  # the real call-state client, held at the chosen await point
            async def connector_call(self, *a):
                if point == "before_the_gate_lands":
                    reached.set()
                    await never.wait()
                out = await real.connector_call(*a)
                if point == "after_the_gate_granted":  # call-state granted; its answer is still on the way
                    reached.set()
                    await never.wait()
                return out

            async def connector_result(self, *a):
                return await real.connector_result(*a)

        async def fetch(*a):
            reached.set()
            await never.wait()
        rt.client = Client()
        if point == "during_the_fetch":
            rt._fetch = fetch
        t = asyncio.ensure_future(rt.call("lookup_crm", h.call_id, {}))  # customer_data: call-state names whose record
        await reached.wait()
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await asyncio.gather(*rt.reports)
    h.runner.run(go())
    assert not [k for k in b._grants if k[0] == h.call_id]
    assert b.allow(K, "another", "f" * 32) == "probe"  # the slot is free for the next caller, and nothing was counted
