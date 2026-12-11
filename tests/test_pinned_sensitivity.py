"""The sensitivity policy is pinned on the call with each agent, and the worker takes slots and a vocabulary only from a record it verified."""
from dataclasses import replace

import pytest
from sensitivity_fixtures import ORDER, v1, v2

from synapse.callstate.studiopin import pin_agents
from synapse.guard import sensitivity_baseline as baseline
from synapse.studio.activeset import Locked, builtin_activeset
from synapse.studio.blocks import sensitivity as s
from synapse.studio.blocks import tool as t
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.common import sha256_of
from synapse.studio.seed import seed_bodies
from synapse.workers import pinned

HTTP = {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/orders/{order_ref}",
        "params": [{"name": "order_ref", "type": "string", "pattern": "ORD-[0-9]{4}", "max_length": 8, "sensitivity": "order_ref"}],
        "result": [{"name": "status", "type": "string", "data_class": "personal"}]}
TOOL = t.ToolDef(name="orders_lookup", impl="orders_lookup", backend="http", title="Order", http=HTTP,
                 config={"min_tier": "voice_verified", "max_calls": 3})


def record(policy=None):
    base = next(iter(seed_bodies().values()))
    a = AgentDef.model_validate({**base, "name": "order_helper", "grants": ["orders_lookup"], "knowledge_tags": [], "routing": None,
                                 "scenarios": [], "guardrail": None, "policies": [], "entry_tier": "unverified",
                                 "prompt": {**base["prompt"], "tool_notes": {}}})
    aset = replace(builtin_activeset(), tools={"orders_lookup": (Locked("orders_lookup", "v002", "1" * 64), TOOL)},
                   agents={"order_helper": (Locked("order_helper", "v001", "0" * 64), a)})
    if policy is not None:
        d = s.SensitivityDef.model_validate(policy)
        aset = replace(aset, sensitivity=(Locked("sensitivity", "v002", sha256_of(d)), d))
    return pin_agents({"agent:order_helper": {"version": "v001", "sha256": "0" * 64}}, aset)["order_helper"]


def test_a_record_with_no_policy_pins_the_code_default_and_opens_no_slot():
    rec = record()
    assert rec["sensitivity"] == {"version": "", "sha256": "", "policy": None, "baseline_sha256": baseline.SENSITIVITY_BASELINE_SHA}
    p = pinned.build("order_helper", rec)
    assert p.slots == () and p.vocab is None


def test_a_record_with_the_order_policy_opens_the_slot_the_tool_declares():
    rec = record(v2())
    assert rec["sensitivity"]["version"] == "v002" and rec["sensitivity"]["policy"]["classes"][0]["id"] == "order_ref"
    p = pinned.build("order_helper", rec)
    (slot,) = p.slots
    assert (slot.cls, slot.tool, slot.param, slot.prefix) == ("order_ref", "orders_lookup", "order_ref", "ORD-")
    assert p.policy_version == "v002"


def test_a_policy_without_the_class_opens_nothing_even_when_the_tool_declares_it():
    assert pinned.build("order_helper", record(v1())).slots == ()


def test_a_worker_with_another_baseline_refuses_the_agent():
    rec = record(v2())
    rec["sensitivity"]["baseline_sha256"] = "0" * 64
    with pytest.raises(pinned.Refused) as e:
        pinned.build("order_helper", rec)
    assert e.value.code == "stale_image"


def test_a_pinned_policy_that_fails_its_own_check_refuses_the_agent():
    rec = record(v2())
    rec["sensitivity"]["policy"]["classes"][0] = {**ORDER, "labels": ["card number"]}  # the gate would have refused this
    with pytest.raises(pinned.Refused) as e:
        pinned.build("order_helper", rec)
    assert e.value.code == "body_invalid"


def test_a_policy_change_is_verified_again_though_the_agent_did_not_change():
    pinned._built.clear()
    first = record(v1())
    pinned.register({"order_helper": first})
    assert pinned.lookup("order_helper").slots == ()
    pinned.register({"order_helper": record(v2())})
    assert len(pinned.lookup("order_helper").slots) == 1
    pinned._built.clear()


def test_an_old_record_with_no_sensitivity_key_still_builds_with_no_slot():
    rec = record()
    del rec["sensitivity"]
    assert pinned.build("order_helper", rec).slots == ()


def test_a_policy_body_that_does_not_match_its_sha_refuses_the_agent():
    rec = record(v2())
    rec["sensitivity"]["policy"]["title"] = "Edited after the gate"
    with pytest.raises(pinned.Refused) as e:
        pinned.build("order_helper", rec)
    assert e.value.code == "body_invalid"
