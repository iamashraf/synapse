"""An admin builds an http tool from the console's form and grants it: only the lifecycle routes, no code."""
import pytest

from synapse.studio import forms
from synapse.studio.activeset import builtin_activeset
from synapse.studio.bundle import store_activeset
from test_studio_api_lifecycle import B, env  # noqa: F401 (fixture)
from test_studio_forms import agent_body

TOOL, AGENT = "crm_profile", "card_coach"


@pytest.fixture
def live(env):  # noqa: F811
    env.s.activeset = lambda: store_activeset(env.store)  # as the service wires it: what is live is what agents may grant
    return env


def tool_body(env):
    body = env.call("GET", f"{B}/tool/{TOOL}/schema").json()["template"]
    body["title"] = "Customer profile"
    body["http"] |= {"path": "/customers/{customer_id}/profile", "result": [{"name": "segment", "type": "string"}]}
    return body


def go_live(env, kind, name, body):
    assert env.draft(kind, name, body).status_code == 201
    r = env.publish(kind, name)
    assert r.status_code == 201, r.text
    v = r.json()["version"]
    for r in (env.gate(v, kind, name), env.promote(v, "test", kind, name)):
        assert r.status_code == 200, r.text
    assert env.store.get_gate(kind, name, v).status == "passed", env.store.get_gate(kind, name, v).report
    if kind == "agent":
        assert env.call("GET", f"{B}/agent/{name}/impact?version={v}").status_code == 200
    env.second_approval(v, kind, name)
    r = env.promote(v, "live", kind, name)
    assert r.status_code == 200, r.text
    return v


def test_a_new_tool_name_starts_as_an_http_tool_and_a_builtin_name_does_not():
    got = forms.form("tool", TOOL, builtin_activeset())
    assert got["template"]["backend"] == "http" and got["template"]["impl"] == TOOL
    assert TOOL in [c["value"] for c in got["choices"]["impl"]]
    assert forms.form("tool", "list_cards", builtin_activeset())["template"] == {"name": "list_cards"}


def test_a_new_tool_goes_live_is_granted_and_cannot_be_removed_while_in_use(live):
    v = go_live(live, "tool", TOOL, tool_body(live))
    picks = live.call("GET", f"{B}/agent/{AGENT}/schema").json()["choices"]["grants"]
    assert TOOL in [c["value"] for c in picks]
    go_live(live, "agent", AGENT, agent_body() | {"grants": [TOOL]})
    for step in ("retire", "disable"):
        r = live.call("POST", live.vpath(v, "tool", TOOL) + f"/{step}", json={"reason_code": "manual"},
                      headers={"if-match": f'"{live.sha(v, "tool", TOOL)}"'})
        assert r.status_code == 409, r.text
        e = r.json()["error"]
        assert e["refusal"] == "in_use" and [i["path"] for i in e["issues"]] == [f"agent:{AGENT}"]


def test_an_unused_tool_can_be_revoked(live):
    v = go_live(live, "tool", TOOL, tool_body(live))
    r = live.call("POST", live.vpath(v, "tool", TOOL) + "/disable", json={"reason_code": "manual"},
                  headers={"if-match": f'"{live.sha(v, "tool", TOOL)}"'})
    assert r.status_code == 200, r.text
