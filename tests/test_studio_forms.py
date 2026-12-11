"""GET /blocks/{kind}/{name}/schema: what the console's definition form is built from, and the title in the block list."""
import json
from pathlib import Path

import pytest

from synapse.studio import forms
from synapse.studio.activeset import builtin_activeset
from synapse.studio.blocks.agent import AgentDef, validate_agent
from test_studio_api_lifecycle import B, GUARD, env  # noqa: F401 (fixture)


def agent_body(name="card_coach"):
    """As the console form sends it: the template filled in, whole numbers as JSON integers."""
    body = forms.form("agent", name, builtin_activeset())["template"]
    body |= {"title": "Card coach", "purpose": "Explain card controls.", "grants": ["list_cards"],
             "prompt": {"role": "You explain card controls.", "style": "", "tool_notes": {}}}
    body["routing"] = {"menu": "card controls", "queue": "cards", "intents_yes": [f"show my card controls {w}" for w in
                       ("now", "please", "today", "again", "soon")], "intents_no": ["close my account", "open a loan", "branch hours"]}
    body["voice"] = {"speed": 1}
    return json.loads(json.dumps(body))


def test_the_filled_template_is_a_valid_agent():
    a = builtin_activeset()
    assert validate_agent(AgentDef.model_validate(agent_body()), a.directory()) == []


def test_agent_form_offers_tools_with_tier_and_state_change_and_text_limits(env):  # noqa: F811
    r = env.call("GET", f"{B}/agent/card_coach/schema")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["schema"]["properties"]["title"]["maxLength"] == 60
    tools = {c["value"]: c for c in got["choices"]["grants"]}
    assert tools["request_freeze"]["state_changing"] and tools["request_freeze"]["tier"] == "strong_verified"
    assert not tools["list_cards"]["state_changing"]
    assert [c["value"] for c in got["choices"]["model_role"]] == ["voice", "voice.card_coach"]
    assert got["choices"]["knowledge_tags"]
    assert got["template"]["name"] == "card_coach"


@pytest.mark.parametrize("kind", ["tool", "guardrail", "policy", "template", "agent"])
def test_every_form_kind_has_a_schema_and_a_named_template(env, kind):  # noqa: F811
    got = env.call("GET", f"{B}/{kind}/x_one/schema").json()
    assert "name" in got["schema"]["properties"] and got["template"]["name"] == "x_one"


@pytest.mark.parametrize("kind", ["flow", "binding"])
def test_flows_and_bindings_keep_their_own_editors(env, kind):  # noqa: F811
    assert env.call("GET", f"{B}/{kind}/x_one/schema").status_code == 404


def test_the_block_list_carries_the_title(env):  # noqa: F811
    assert env.draft().status_code == 201
    assert env.call("GET", B).json()["items"][0]["title"] == GUARD["title"]


def test_the_console_fixture_is_the_real_form_of_every_kind():
    """Regenerate with {k: forms.form(k, "new_" + k, builtin_activeset()) for k in forms.MODELS} when this fails."""
    path = Path(__file__).parents[1] / "synapse/console/web/src/features/workflows/blockForms.fixture.json"
    real = {k: forms.form(k, "new_" + k, builtin_activeset()) for k in forms.MODELS}
    assert json.loads(path.read_text()) == json.loads(json.dumps(real))


def test_a_studio_tool_that_writes_is_shown_as_a_write_and_one_that_reads_as_a_read(tmp_path):
    """A PUT http tool (delivery_change_address) is a write in the agent form's grant choices and in the flow palette."""
    from dataclasses import replace
    from synapse.console.flows_api import catalogue
    from test_mcp_tools import MOVE, TRACK
    a = builtin_activeset()
    lock = next(iter(a.tools.values()))[0]
    a = replace(a, tools={**a.tools, MOVE.name: (lock, MOVE), TRACK.name: (lock, TRACK)})
    grants = {c["value"]: c for c in forms.form("agent", "x_one", a)["choices"]["grants"]}
    assert grants[MOVE.name]["state_changing"] and not grants[TRACK.name]["state_changing"]
    palette = {t["name"]: t for t in catalogue(tmp_path, a.to_flow_catalogue())["tools"]}
    assert (palette[MOVE.name]["side_effect"], palette[TRACK.name]["side_effect"]) == ("write", "read")


def test_grant_choices_with_the_same_title_say_their_id():
    from dataclasses import replace
    from synapse.console.studio_api import lc_mask
    a = builtin_activeset()
    lock, first = a.tools["list_cards"]
    a = replace(a, tools={**a.tools, "vt_hours": (lock, first.model_copy(update={"name": "vt_hours"}))})
    got = {c["value"]: c["label"] for c in lc_mask(forms.form("agent", "x_one", a)["choices"])["grants"]}
    assert got["vt_hours"] == f"{first.title} (vt_hours)" and got["list_cards"] == f"{first.title} (list_cards)"
    assert got["request_freeze"] == a.tools["request_freeze"][1].title


def test_the_starting_values_the_form_fills_in_pass_their_schema():
    from synapse.studio.blocks.guardrail import KnowledgeAnswers
    a = forms.form("agent", "x_one", builtin_activeset())["template"]
    assert a["routing"] is None  # optional: a blank routing block fails its pattern and its phrase counts
    body = {k: v for k, v in agent_body().items() if k != "routing"}
    assert validate_agent(AgentDef.model_validate(body), builtin_activeset().directory()) == []
    KnowledgeAnswers.model_validate(forms.form("guardrail", "x_one", builtin_activeset())["template"]["knowledge"])


def test_the_block_list_says_a_tools_kind_so_the_tools_screen_can_list_studio_tools(env):  # noqa: F811
    from test_mcp_tools import MOVE
    assert env.draft("tool", MOVE.name, MOVE.model_dump(mode="json")).status_code == 201
    assert env.draft().status_code == 201
    got = {i["name"]: i for i in env.call("GET", B).json()["items"]}
    assert got[MOVE.name]["backend"] == "http" and "backend" not in got["g_one"]


def test_guardrail_form_offers_only_escalations_that_change_behaviour():
    """prompt_injection and caller_asks_for_person are always on in call-state, so the form must not offer them; old bodies still validate."""
    from synapse.guard import floor
    from synapse.guard.profile import OFFERED_ESCALATIONS
    from synapse.studio.assistant.tools import GUARDRAIL_EXAMPLE
    from synapse.studio.blocks.guardrail import GuardrailDef
    got = [c["value"] for c in forms.form("guardrail", "g", builtin_activeset())["choices"]["escalate_on"]]
    assert got == ["sentiment_negative_twice", "tool_refused_twice"] == sorted(OFFERED_ESCALATIONS)
    assert set(GUARDRAIL_EXAMPLE["escalate_on"]) <= OFFERED_ESCALATIONS  # the assistant's copyable example changes behaviour too
    assert {"prompt_injection", "caller_asks_for_person"} <= floor.ESCALATIONS
    GuardrailDef.model_validate({**GUARDRAIL_EXAMPLE, "escalate_on": ["prompt_injection", "tool_refused_twice"]})  # an old body still validates
