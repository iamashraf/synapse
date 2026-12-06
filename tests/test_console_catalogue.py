"""GET /api/catalogue: derived from the loader and validator, never hand-copied."""
import typing

from console_fixtures import Env
from synapse.flow import model, validate
from synapse.flow.catalogue import DEFAULT


def catalogue(tmp_path):
    env = Env(tmp_path)
    r = env.sup.get("/api/catalogue")
    assert r.status_code == 200
    return env, r.json()


def test_shape_is_the_contract(tmp_path):
    _, c = catalogue(tmp_path)
    assert set(c) == {"step_types", "agents", "tools", "lines", "limits"}
    assert {t["type"] for t in c["step_types"]} == {"say", "collect", "agent", "confirm", "review", "action", "end", "escalate"}
    for t in c["step_types"]:
        assert set(t) == {"type", "fields", "events"} and set(t["events"]) == {"fixed", "prefixes"}
        for f in t["fields"]:
            assert {"name", "kind", "required"} <= set(f) and f["kind"] in {"string", "int", "bool", "enum", "list", "map"}
    assert {"id", "label", "tools", "prompt_version"} == set(c["agents"][0])
    assert {"name", "label", "state_changing"} == set(c["tools"][0])


def test_every_step_type_the_loader_accepts_is_listed(tmp_path):
    _, c = catalogue(tmp_path)
    accepted = {typing.get_args(m.model_fields["type"].annotation)[0] for m in typing.get_args(typing.get_args(model.Step)[0])}
    assert {t["type"] for t in c["step_types"]} == accepted


def test_fields_and_events_come_from_the_models_and_tables(tmp_path):
    _, c = catalogue(tmp_path)
    by = {t["type"]: t for t in c["step_types"]}
    say = {f["name"]: f for f in by["say"]["fields"]}
    assert say["timeout_s"] == {"name": "timeout_s", "kind": "int", "required": True, "min": 5, "max": 120}
    assert say["required"]["kind"] == "bool" and say["required"]["required"] is False
    assert {f["name"]: f.get("options") for f in by["collect"]["fields"]}["slot"] == ["choice", "verification"]
    assert "on" not in {f["name"] for f in by["say"]["fields"]} and "type" not in {f["name"] for f in by["say"]["fields"]}
    for kind, t in by.items():
        assert t["events"]["fixed"] == sorted(validate.EVENTS_BY_TYPE[kind])
        assert t["events"]["prefixes"] == list(validate.PREFIXES_BY_TYPE.get(kind, ()))
    assert by["agent"]["events"]["prefixes"] == ["handoff_", "confirm_"]
    agent = {f["name"]: f for f in by["agent"]["fields"]}
    assert list(agent) == ["lines", "agent", "tools", "entry_line", "max_turns", "timeout_s", "goal"]
    assert agent["goal"] == {"name": "goal", "kind": "string", "required": False, "max": 200}


def test_agents_tools_lines_limits(tmp_path):
    _, c = catalogue(tmp_path)
    agents = {a["id"]: a for a in c["agents"]}
    assert agents["lost_card"]["tools"] == ["check_balance", "list_cards", "list_transactions", "order_replacement_card", "recall_memory", "request_freeze"]
    assert agents["front_door"]["prompt_version"] == "v001"
    assert {t["name"]: t["state_changing"] for t in c["tools"]}["request_freeze"] is True
    assert {t["name"]: t["state_changing"] for t in c["tools"]}["list_cards"] is False
    assert {line["id"] for line in c["lines"]} == set(DEFAULT.line_ids)
    greeting = next(line for line in c["lines"] if line["id"] == "GREETING")
    assert greeting["kind"] == "fixed" and greeting["text"].startswith("Hello")
    assert c["limits"]["max_steps"] == model.MAX_STEPS and c["limits"]["max_bytes"] == model.MAX_BYTES


def test_an_agent_without_an_active_prompt_has_no_version(tmp_path):
    env = Env(tmp_path)
    (env.prompts / "registry.json").write_text('{"agents": {}}')
    assert {a["id"]: a["prompt_version"] for a in env.sup.get("/api/catalogue").json()["agents"]} == {
        "front_door": None, "lost_card": None, "general_help": None, "products_loans": None}


def test_catalogue_needs_flows_read(tmp_path):
    env = Env(tmp_path)
    assert env.agent.get("/api/catalogue").status_code == 403
    assert env.agent.get("/api/catalogue").json()["error"]["code"] == "forbidden"
    anon = env.session("alice")
    anon.cookies.clear()
    assert anon.get("/api/catalogue").status_code == 401
