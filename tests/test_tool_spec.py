"""The typed ToolSpec registry for the built-in tools: derived from the studio catalogue, no worker import."""
import subprocess
import sys

import pytest
from pydantic import ValidationError

from synapse.studio.catalogue import FRONT_DOOR, IMPLS
from synapse.tools.spec import CONTROL, TIMEOUTS, ToolSpec, builtin_specs


def spec(**kw):
    base = dict(name="lookup_crm", kind="connector", title="CRM", side_effect="read", min_tier="unverified",
                data_class="customer_data", timeout_s=3.0, max_calls=5)
    return ToolSpec(**{**base, **kw})


def test_every_impl_maps_to_a_spec():
    assert set(builtin_specs()) == {i.id for i in IMPLS + FRONT_DOOR} | CONTROL


def test_side_effect_from_actions_with_overrides():
    s = builtin_specs()
    assert s["request_freeze"].side_effect == s["order_replacement_card"].side_effect == "write"
    assert s["list_cards"].side_effect == "read"
    assert s["forget_me"].side_effect == s["verify_caller"].side_effect == "write"


def test_kind_and_data_class():
    s = builtin_specs()
    assert s["search_knowledge"].data_class == "public"
    assert {n for n, x in s.items() if x.data_class == "customer_data"} == set(s) - {"search_knowledge"}
    assert s["transfer"].kind == "control"


def test_confirm_and_max_calls_from_impl():
    s = builtin_specs()
    assert s["request_freeze"].confirm == "readback" and s["list_cards"].confirm == "none"
    assert s["request_freeze"].max_calls == 2 and s["transfer"].max_calls == 1 and s["transfer"].min_tier == "unverified"


def test_retries_on_a_write_is_refused():
    with pytest.raises(ValidationError):
        spec(side_effect="write", retries=1)
    assert spec(retries=2).retries == 2


def test_timeout_bounds():
    for bad in (0.4, 31):
        with pytest.raises(ValidationError):
            spec(timeout_s=bad)
    assert spec(timeout_s=0.5).timeout_s == 0.5 and spec(timeout_s=30).timeout_s == 30


def test_name_tier_and_description_are_checked():
    for bad in ({"name": "crm2"}, {"min_tier": "gold"}, {"description": "two\nlines"}, {"title": "x" * 61}, {"retries": 3}, {"timeout": 3.0}):
        with pytest.raises(ValidationError):
            spec(**bad)


def test_builtins_retry_nothing():
    assert all(x.retries == 0 for x in builtin_specs().values())


def test_knowledge_timeout_matches_the_client():
    from synapse.workers import knowledge
    assert TIMEOUTS["search_knowledge"] == knowledge.TIMEOUT == builtin_specs()["search_knowledge"].timeout_s


def test_import_pulls_no_worker_module():
    code = "import sys, synapse.tools.spec; assert not [m for m in sys.modules if m.startswith('synapse.workers')]"
    subprocess.run([sys.executable, "-c", code], check=True)
