"""A result field's data_class says what the platform may show: public passes unmasked, personal (the default) stays masked."""
import json

from synapse.studio.blocks.common import dump
from synapse.studio.blocks.tool import ToolDef, validate_tool
from synapse.workers.common import TurnEvidence
from synapse.workers.mcp_tools import _model_view, explained


def mk(result, tier="unverified", **kw):
    return ToolDef.model_validate({"name": "fx_rate", "impl": "fx_rate", "backend": "mcp", "title": "Rate", "config": {"min_tier": tier, "max_calls": 2},
                                   "mcp": {"server": "fx", "tool": "rate", "write": False, "result": result, **kw}})


RATE = mk([{"name": "rate", "type": "string", "data_class": "public"}, {"name": "balance", "type": "integer", "data_class": "personal"}])


def test_a_public_field_reaches_the_model_and_a_personal_or_undeclared_one_stays_masked():
    out = _model_view({"rate": "1.0850", "balance": 1200345678, "extra": "4111111111111111"}, RATE.mcp)
    assert out["rate"] == "1.0850" and out["balance"] == "[number withheld]" and "4111" not in json.dumps(out)


def test_items_rows_follow_the_same_rule():
    td = mk([{"name": "rate", "type": "string", "data_class": "public"}, {"name": "acct", "type": "string"}], items="rows")
    out = _model_view({"rows": [{"rate": "1.0850", "acct": "ACC 12345678"}]}, td.mcp)
    assert out["rows"][0]["rate"] == "1.0850" and "12345678" not in out["rows"][0]["acct"]


def test_explain_shows_public_values_and_withholds_the_rest():
    shown = json.loads(explained(json.dumps({"rate": "1.0850", "balance": 5}), RATE.mcp))
    assert shown == {"rate": "1.0850", "balance": "[withheld]"}
    ev = TurnEvidence()
    ev.tool("fx_rate", 0.1, result="x", shown=explained('{"rate": "1.0850"}', RATE.mcp))
    ev.tool("fx_rate", 0.1, result='{"rate": "1.0850"}')  # no shown: withheld as before
    assert [r["result"] for r in ev.tool_runs] == ['{"rate": "1.0850"}', "withheld"]


def test_old_specs_are_unchanged():
    td = mk([{"name": "rate", "type": "string"}])
    assert td.mcp.result[0].data_class is None and "data_class" not in dump(td)["mcp"]["result"][0]
    assert dump(RATE)["mcp"]["result"][0]["data_class"] == "public"


def test_gate_refuses_public_fields_unless_unverified_and_read_only():
    assert validate_tool(RATE) == []
    codes = lambda td: {i.code for i in validate_tool(td)}  # noqa: E731
    f = [{"name": "rate", "type": "string", "data_class": "public"}]
    assert "public_field_not_allowed" in codes(mk(f, tier="voice_verified"))
    assert "public_field_not_allowed" in codes(mk(f, write=True, read_back="ok?"))
    assert "public_field_not_allowed" not in codes(mk([{"name": "rate", "type": "string"}], tier="voice_verified"))


def caps(c, **kw):
    return mk([{"name": "rate", "type": "string"}], capabilities=c, **kw).mcp


def test_write_is_derived_from_capabilities_whatever_the_stored_bool_says():
    assert caps(["read"], write=True).write is False
    assert caps(["read", "write"], write=False).write is True
    assert caps(["execute"], write=False).write is True


def test_an_older_body_is_never_downgraded_and_keeps_its_sha():
    old = mk([{"name": "rate", "type": "string"}], write=True)
    assert old.mcp.write is True and old.mcp.assumed == ["write", "execute"]
    assert "capabilities" not in dump(old)["mcp"]
    assert old.mcp.model_copy(update={"write": False}).assumed == ["read"]
    assert dump(mk([{"name": "rate", "type": "string"}], capabilities=["read"]))["mcp"]["capabilities"] == ["read"]


def test_a_new_tool_with_nothing_chosen_is_refused_but_an_older_body_is_not():
    body = {"name": "fx_rate", "impl": "fx_rate", "backend": "mcp", "title": "Rate", "config": {"min_tier": "voice_verified", "max_calls": 2},
            "mcp": {"server": "fx", "tool": "rate", "read_back": "ok?", "result": [{"name": "rate", "type": "string"}]}}
    assert "capabilities_required" in {i.code for i in validate_tool(ToolDef.model_validate(body))}
    assert "capabilities_required" not in {i.code for i in validate_tool(ToolDef.model_validate({**body, "mcp": {**body["mcp"], "write": True}}))}
    assert "capabilities_required" not in {i.code for i in validate_tool(ToolDef.model_validate({**body, "mcp": {**body["mcp"], "capabilities": ["read"]}}))}


def test_the_list_row_carries_capabilities_and_marks_an_assumed_one():
    from synapse.studio.api.lifecycle import _capabilities
    assert _capabilities({"mcp": {"write": False}}) == {"capabilities": ["read"], "capabilities_assumed": True}
    assert _capabilities({"mcp": {"write": True}})["capabilities"] == ["write", "execute"]
    assert _capabilities({"mcp": {"capabilities": ["read"], "write": False}}) == {"capabilities": ["read"]}
    assert _capabilities({"http": {}}) == {}


def test_capabilities_cannot_be_empty_and_a_public_field_needs_read_only():
    import pytest
    with pytest.raises(ValueError):
        caps([])
    f = [{"name": "rate", "type": "string", "data_class": "public"}]
    assert validate_tool(mk(f, capabilities=["read"])) == []
    assert "public_field_not_allowed" in {i.code for i in validate_tool(mk(f, capabilities=["read", "execute"], read_back="ok?"))}


def test_explain_reads_the_result_the_model_is_given_quoted():
    from synapse.workers.common import safe_tool_result
    quoted = safe_tool_result(json.dumps(_model_view({"rate": "1.0850", "balance": 5}, RATE.mcp)))
    assert json.loads(explained(quoted, RATE.mcp)) == {"rate": "1.0850", "balance": "[withheld]"}


def test_a_new_field_with_no_data_class_is_refused_and_an_explicit_choice_is_not():
    undecided = mk([{"name": "rate", "type": "string"}])
    assert undecided.mcp.result[0].data_class is None
    assert "data_class_required" in {i.code for i in validate_tool(undecided, new=True)}
    for c in ("personal", "public"):
        assert "data_class_required" not in {i.code for i in validate_tool(mk([{"name": "rate", "type": "string", "data_class": c}]), new=True)}


def test_choosing_personal_is_kept_and_an_undecided_body_keeps_its_sha():
    assert dump(mk([{"name": "rate", "type": "string", "data_class": "personal"}]))["mcp"]["result"][0]["data_class"] == "personal"
    assert "data_class" not in dump(mk([{"name": "rate", "type": "string"}]))["mcp"]["result"][0]


def test_an_undecided_field_stays_masked_like_personal():
    out = _model_view({"rate": "1.0850", "balance": 5}, mk([{"name": "rate", "type": "string"}]).mcp)
    assert out["rate"] != "1.0850"


def test_a_tool_is_public_when_every_result_field_is_public():
    pub = lambda *cs: mk([{"name": f"f_{chr(97+i)}", "type": "string", **({"data_class": c} if c else {})} for i, c in enumerate(cs)]).mcp.public  # noqa: E731
    assert pub("public", "public") and not pub("public", "personal") and not pub("public", None) and not pub(None)


def test_an_older_tool_ticked_public_stays_public():
    assert mk([{"name": "rate", "type": "string"}], data_class="public").mcp.public


def test_all_public_tool_is_shown_to_tracing_and_a_mixed_one_is_not():
    from synapse import tracing
    from synapse.workers.mcp_tools import make_tools
    allp = mk([{"name": "rate", "type": "string", "data_class": "public"}])
    mixed = ToolDef.model_validate({**allp.model_dump(), "name": "fx_mix", "impl": "fx_mix", "mcp": {**allp.model_dump()["mcp"], "result": [
        {"name": "rate", "type": "string", "data_class": "public"}, {"name": "b", "type": "string", "data_class": "personal"}]}})
    make_tools(type("H", (), {})(), (("fx_rate", 1, allp), ("fx_mix", 1, mixed)))
    assert tracing.public_tool("fx_rate") and not tracing.public_tool("fx_mix")
    tracing.set_studio_tools({})


def test_a_published_body_with_an_undecided_field_still_loads():
    assert "data_class_required" not in {i.code for i in validate_tool(mk([{"name": "rate", "type": "string"}]))}


def test_a_route_above_field_is_withheld_from_the_model_only_above_its_limit_and_other_fields_are_unchanged():
    td = mk([{"name": "amount", "type": "integer", "route_above": 100}, {"name": "qty", "type": "integer"}])
    assert _model_view({"amount": 140, "qty": 2}, td.mcp) == {"amount": "[number withheld]", "qty": 2}
    # within the limit the agent can quote it (the refund_quote demo: ORD-482 is 60); the limit itself is within
    assert _model_view({"amount": 60, "qty": 2}, td.mcp) == {"amount": 60, "qty": 2}
    assert _model_view({"amount": 100}, td.mcp) == {"amount": 100}
    # not a whole number: it cannot be read against the limit, so it stays withheld
    assert _model_view({"amount": "60"}, td.mcp) == {"amount": "[number withheld]"}
