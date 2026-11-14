"""Today's call-state refusals, recorded from the legacy code before it was moved, must come out of the library unchanged.

tests/fixtures/policy_golden.json holds the inputs and what the legacy functions and routes answered."""
import json
from pathlib import Path

import pytest

from synapse.callmemory import CallMemory
from synapse.policy import calls, conditions  # noqa: F401  (conditions registers CONDITIONS)
from synapse.policy.engine import CONDITIONS, authorize
from synapse.policy.model import Resource
from tests.policy_cases import (AGENT_CAP, BROWSER_ANON, BROWSER_CALLER, CALL_ID, NOW, OWNERS, HANDLES, call_res, ctx, facts)

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "policy_golden.json").read_text())
FNS = {"handoff_refusal", "joined_refusal", "action_refusal", "pending_refusal"}
STATUS = {"call ended": 409, "already verified": 409, "handoff pending": 409, "no handoff pending for lost_card": 409,
          "no handoff pending for front_door": 409, "no handoff pending for unknown": 409}
PENDINGS = {"none": None, "other_unconfirmed": ("CARD-1001-B", None), "unconfirmed": ("CARD-1001-A", None),
            "confirmed_fresh": ("CARD-1001-A", 10), "confirmed_stale": ("CARD-1001-A", 121)}


def run_condition(fn: str, i: dict):
    """The new code's answer for one function row: the moved function, or the condition that wraps it."""
    if fn == "handoff_refusal":
        return calls.handoff_refusal({"state": i["state"]}, CallMemory(active=i["active"], hops=i["hops"], tier=i.get("tier", "strong_verified")), i["to"], 6)
    if fn == "pending_refusal":
        return calls.pending_refusal({"pending_handoff": i["pending_handoff"]}, i["to"])
    if fn == "joined_refusal":
        return calls.joined_refusal({"pending_handoff": i["pending_handoff"]}, i["agent"])  # joined_ok is covered by route.joined
    c = ctx(facts(active=i["active"], tier=i["tier"]))
    return CONDITIONS["action_allowed"](AGENT_CAP, call_res(name=i["name"]), c)


def decide(entry: dict) -> tuple[int, str | None]:
    """The library's answer for one route row, as the (status, reason) the legacy route gave."""
    i, fn = entry["inputs"], entry["fn"]
    if fn == "route.handoff":
        c = ctx(facts(i["state"], None, i["pending_handoff"], active=i["active"], hops=i["hops"], tier=i.get("tier", "strong_verified")))
        d = authorize(AGENT_CAP, "call.handoff", call_res(to=i["to"]), c)
    elif fn == "route.joined":
        d = authorize(AGENT_CAP, "call.joined", call_res(agent=i["agent"]), ctx(facts(pending_handoff=i["pending_handoff"])))
    elif fn == "route.action":
        p = PENDINGS[i["pending"]]
        pending = None if p is None else {"card_id": p[0], "confirmed_at": None if p[1] is None else NOW - p[1]}
        real = HANDLES.get(i["card"])
        res = Resource("card", CALL_ID, attrs={"name": i["name"], "card_real": real, "card_owner": OWNERS.get(real)})
        c = ctx(facts(i["state"], None if i["state"] == "unverified" else "C1001", None, pending, i["active"], i["tier"]))
        d = authorize(AGENT_CAP, f"bank.{i['name']}", res, c)
    elif fn == "route.verify":
        c = ctx(facts(i["state"], i["customer"]))
        d = authorize(BROWSER_CALLER, "call.verify", call_res(customer_id=i["body_customer"], locked=i["failures"] >= 3), c)
    else:
        res = Resource("call", attrs={"origin_ok": i["origin_ok"], "admit_refusal": i["admit_refusal"]})
        d = authorize(BROWSER_ANON, "call.create", res, ctx())
        return (200 if d.allow else 403 if d.reason == "origin" else 429), (None if d.allow else d.reason)
    return (200 if d.allow else STATUS.get(d.reason, 403)), (None if d.allow else d.reason)


def test_golden_table_is_large_and_covers_every_kind():
    assert len(GOLDEN) > 200
    assert {e["fn"].split(".")[-1] for e in GOLDEN} >= {"handoff_refusal", "joined_refusal", "action_refusal", "pending_refusal",
                                                          "handoff", "joined", "action", "verify", "create"}


@pytest.mark.parametrize("entry", [e for e in GOLDEN if e["fn"] in FNS], ids=lambda e: f"{e['fn']}-{sorted(e['inputs'].items())}")
def test_library_conditions_match_legacy_refusals(entry):
    assert run_condition(entry["fn"], entry["inputs"]) == entry["reason"]


@pytest.mark.parametrize("entry", [e for e in GOLDEN if e["fn"].startswith("route.")], ids=lambda e: f"{e['fn']}-{sorted(e['inputs'].items())}")
def test_library_decisions_match_what_the_legacy_routes_answered(entry):
    status, reason = decide(entry)
    assert status == entry["status"]
    assert reason == entry.get("detail", entry.get("reason"))


def test_calls_module_functions_equal_callstate_policy_reexports():
    import synapse.callstate.policy as old
    import synapse.policy.calls as new
    assert all(getattr(old, n) is getattr(new, n) for n in ("handoff_refusal", "joined_refusal", "action_refusal", "pending_refusal"))
