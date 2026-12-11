"""A declared-public result field's value is carried as a structured `public` list on the tool run (made by the worker from the
tool's spec only), so call-state and the console keep it while masking every other digit run. Anything else stays masked."""
import json

import pytest

from synapse.callstate.transcript import tool_results
from synapse.console.calls_api import ToolRun as ConsoleRun
from synapse.guard import mask_keeping
from synapse.workers.common import TurnEvidence, turn_timings
from synapse.workers.mcp_tools import explained, public_values
from test_callstate_staff_wiring import build, new, w
from test_result_field_class import RATE

OUT = json.dumps({"currency": "EUR", "rate": "1.0850", "balance": 1200345678})


def test_the_worker_carries_only_the_declared_public_values():
    assert public_values(OUT, RATE.mcp) == ["1.0850"]
    assert public_values("not json", RATE.mcp) == []
    assert public_values(json.dumps({"rate": "4111 1111 1111 1111 x;"}), RATE.mcp) == []  # outside the safe charset: masked as before


def test_a_forged_marker_in_tool_output_is_just_a_withheld_field():
    forged = json.dumps({"rate": "1.0850", "public": ["4821"], "public_values": ["4821"], "pin": "4821"})
    assert public_values(forged, RATE.mcp) == ["1.0850"] and "4821" not in explained(forged, RATE.mcp)


def test_mask_keeping_keeps_only_a_whole_delimited_value():
    text = '{"rate":"1.0850","note":"call 4821"}'
    assert mask_keeping(text, ["1.0850"]) == '{"rate":"1.0850","note":"call [number withheld]"}'
    assert "1.0850" not in mask_keeping('{"x":"21.08509"}', ["1.0850"]) and "[number withheld]" in mask_keeping('{"x":"21.08509"}', ["1.0850"])
    assert mask_keeping(text, ["4821"]) == mask_keeping(text, [])  # inside a longer value, not a whole one


def test_the_turn_timings_carry_public_beside_the_result():
    ev = TurnEvidence()
    ev.tool("fx_rate", 0.1, result="x", shown=explained(OUT, RATE.mcp), public=public_values(OUT, RATE.mcp))
    ev.tool("other", 0.1, result="x")
    [a, b] = turn_timings({"tool_runs": ev.tool_runs})["tools"]
    assert a["public"] == ["1.0850"] and "public" not in b


def run(**kw):
    return {"name": "fx_rate", "s": 0.1, "result": '{"currency":"EUR","rate":"1.0850","balance":"[withheld]"}', **kw}


def say(c, call, tools):
    return c.post(f"/calls/{call['call_id']}/transcript", headers=w(call), json={"who": "agent", "text": "ok", "seq": 1, "timings": {"tools": tools}})


@pytest.fixture
def world(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    return app, c, new(c, app)


def stored(app):
    return [e["data"] for e in app.state.store.events_after(0)[0] if e["kind"] == "call.transcript"][0]["tools"][0]["result"]


def test_call_state_keeps_the_public_value_and_masks_the_rest(world):
    app, c, call = world
    assert say(c, call, [run(public=["1.0850"], result=run()["result"].replace('"[withheld]"', '"x 4821"'))]).status_code == 204
    assert stored(app) == '{"currency":"EUR","rate":"1.0850","balance":"x [number withheld]"}'


def test_the_same_digits_with_no_marker_stay_masked(world):
    app, c, call = world
    say(c, call, [run()])
    assert "1.0850" not in stored(app) and "[number withheld]" in stored(app)


def test_a_marker_that_is_not_a_delimited_value_of_the_result_is_dropped_or_refused(world):
    app, c, call = world
    assert say(c, call, [run(public=["4821"], result='{"pin":"4821 x"}')]).status_code == 204
    assert "4821" not in stored(app)
    assert say(c, call, [run(public=['1"; drop'])]).status_code == 422
    assert say(c, call, [run(public=["1.0850"] * 9)]).status_code == 422


def test_tool_results_and_the_console_run_keep_it_and_old_lines_are_unchanged():
    line = {"timings": {"tools": [{"name": "fx_rate", "result": '{"rate":"1.0850","b":"4821"}', "public": ["1.0850"]},
                                  {"name": "old", "result": "Card 4111111111111111"}]}}
    a, b = tool_results(line)
    assert a["result"] == '{"rate":"1.0850","b":"[number withheld]"}' and a["public"] == ["1.0850"] and "public" not in b
    assert "4111111111111111" not in b["result"]
    assert tool_results(line, ("1.0850",))[0]["result"] == '{"rate":"[removed]","b":"[number withheld]"}'  # a secret is never kept
    r = ConsoleRun.model_validate({"name": "fx_rate", "s": 0.1, "result": a["result"], "public": ["1.0850"]})
    assert r.result == a["result"]
    assert "1.0850" not in ConsoleRun.model_validate({"name": "fx_rate", "s": 0.1, "result": '{"rate":"1.0850"}'}).result


def test_the_console_routes_dump_and_validate_again_and_still_keep_it():
    # the call and explain routes return model_dump() under a response_model: FastAPI validates the dump a second time
    from synapse.console.explain_api import ToolResult
    run = {"name": "fx_rate", "s": 0.1, "result": '{"rate":"1.0850","b":"4821"}', "public": ["1.0850"]}
    for model in (ConsoleRun, ToolResult):
        again = model.model_validate(model.model_validate(run).model_dump())
        assert again.result == '{"rate":"1.0850","b":"[number withheld]"}'
