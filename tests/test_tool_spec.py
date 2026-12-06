"""The typed ToolSpec registry for the built-in tools: derived from the studio catalogue, no worker import."""
import subprocess
import sys

import pytest
from pydantic import ValidationError

from synapse.studio.catalogue import FRONT_DOOR, IMPLS
from synapse.tools.spec import CONTROL, TIMEOUTS, BadShape, ToolSpec, builtin_specs, check_params, connector_spec, shape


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


def weather():
    import json
    import tempfile
    from pathlib import Path
    from synapse.console.tools_api import load_connectors
    from tests.test_connector_owner_file import WEATHER
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "c.json").write_text(json.dumps({"connectors": [WEATHER]}))
        conn = load_connectors(Path(d) / "c.json")["weather"]
    return connector_spec("weather_now", conn), conn


def test_generated_schema_passes_strict_mode():
    from livekit.agents import function_tool, llm
    from synapse.workers.base import assert_strict_schemas
    s, _ = weather()
    schema = s.input.model_json_schema()

    async def run(raw_arguments):
        return ""
    from synapse.console.tools_api import Connector
    from synapse.tools.spec import Param
    c = Connector("t", "h.example.com", 443, "/{q}", (("q", "[A-Z]{3}"),), typed=(("q", Param("[A-Z]{3}", description="code")),))
    s2 = connector_spec("branch_code", c)
    t = function_tool(run, raw_schema={"name": s.name, "description": s.description, "parameters": schema})
    t2 = function_tool(run, raw_schema={"name": s2.name, "description": "Branch.", "parameters": s2.input.model_json_schema()})
    assert_strict_schemas([t, t2])
    sent, sent2 = (x["input_schema"] for x in llm.ToolContext([t, t2]).parse_function_tools("anthropic", strict=True))
    assert sent["additionalProperties"] is False and sent["required"] == ["lat", "lon"]
    lat = sent["properties"]["lat"]
    assert (lat["type"], lat["minimum"], lat["maximum"], lat["description"]) == ("number", -90, 90, "latitude")  # nothing dropped on the way
    assert sent2["properties"]["q"]["pattern"] == "[A-Z]{3}" and sent2["additionalProperties"] is False


def test_connector_spec_fields(monkeypatch):
    s, _ = weather()
    assert (s.kind, s.side_effect, s.breaker, s.max_calls, s.timeout_s, s.retries, s.min_tier, s.data_class) == \
        ("connector", "read", "connector:weather", 5, 3.0, 1, "unverified", "public")
    assert s.description.startswith("Current temperature") and set(s.output.model_fields) == {"temperature_c", "wind_kmh"}
    monkeypatch.setenv("CONNECTOR_MAX_CALLS", "2")
    assert weather()[0].max_calls == 2
    for bad in ("x", "0", "-1", ""):  # a bad setting never crashes the spec: call-state enforces the real cap
        monkeypatch.setenv("CONNECTOR_MAX_CALLS", bad)
        assert weather()[0].max_calls == 5


def test_check_params_formats_then_matches():
    s, c = weather()
    assert check_params(s, c, {"lat": 40.712776, "lon": -74.006}) == {"lat": "40.7128", "lon": "-74.006"}
    assert check_params(s, c, {"lat": 40, "lon": 0}) == {"lat": "40", "lon": "0"}


@pytest.mark.parametrize("args", [
    {"lat": "40.7", "lon": 1.0},  # nothing is coerced (Review Focus 3)
    {"lat": 91, "lon": 1.0}, {"lat": 1.0, "lon": -180.5},
    {"lat": 1.0, "lon": 1.0, "extra": 1}, {"lat": 1.0},
    {"lat": True, "lon": 1.0}, {"lat": float("nan"), "lon": 1.0}, {"lat": float("inf"), "lon": 1.0},
    ["lat", "lon"], None,
])
def test_check_params_refuses(args):
    s, c = weather()
    assert check_params(s, c, args) is None


def test_owner_regex_runs_after_formatting():
    from synapse.console.tools_api import Connector
    from synapse.tools.spec import Param
    c = Connector("t", "h.example.com", 443, "/{n}/{q}", (("n", "[0-9]{1,2}"), ("q", "[A-Z]{3}")), typed=(("n", Param("[0-9]{1,2}", "integer")), ("q", Param("[A-Z]{3}"))))  # every param is typed now
    s = connector_spec("t_tool", c)
    assert s.output is None and s.retries == 1  # Connector.retries defaults to 1: reads retry once
    assert check_params(s, c, {"n": 12, "q": "ABC"}) == {"n": "12", "q": "ABC"}
    assert check_params(s, c, {"n": 123, "q": "ABC"}) is None  # the owner's regex is the last word
    assert check_params(s, c, {"n": 12.0, "q": "ABC"}) is None and check_params(s, c, {"n": 1, "q": "ABCD"}) is None
    assert check_params(s, c, {"n": 1, "q": "xABC"}) is None


def test_shape_keeps_only_declared_fields():
    s, _ = weather()
    out = shape(s, b'{"current": {"temperature_2m": 3.1, "wind_speed_10m": 9, "secret": "x"}, "other": 1}')
    assert out.model_dump() == {"temperature_c": 3.1, "wind_kmh": 9}


@pytest.mark.parametrize("body", [
    b'{"current": {"temperature_2m": 3.1}}', b'{"current": {"temperature_2m": "3.1", "wind_speed_10m": 9}}',
    b'{"current": {"temperature_2m": true, "wind_speed_10m": 9}}', b'{"current": {"temperature_2m": NaN, "wind_speed_10m": 9}}',
    b'not json', b'\xff\xfe', b'[]', b'{"current": 3}',
])
def test_shape_refuses(body):
    s, _ = weather()
    with pytest.raises(BadShape):
        shape(s, body)
