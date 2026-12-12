"""The reliable-tools checklist is enforced when a console tool is created or moved on, not only written down:
a vague description, an undescribed param, an unbounded number or a write connector is refused, audited."""
import json

import pytest

from console_fixtures import Env
from synapse.console.tools_api import ToolsConfig, load_connectors
from synapse.tools.spec import STRING_MAX, check_params, connector_spec, publish_problems

GOOD = {"id": "crm", "host": "crm.example.com", "port": 443, "path": "/branch/{code}", "data_class": "public", "min_tier": "unverified",
        "description": "A bank branch's name, opening hours and phone number, by its branch code.",
        "params": {"code": {"pattern": "[A-Z]{3}", "description": "The three-letter branch code, in capitals."}}}
VAGUE = {"id": "vague", "host": "crm.example.com", "port": 443, "path": "/x/{n}", "data_class": "public", "min_tier": "unverified", "description": "Lookup.",
         "params": {"n": {"pattern": "[0-9]+", "type": "integer"}}}


def load(tmp_path, *entries):
    f = tmp_path / "connectors.json"
    f.write_text(json.dumps({"connectors": list(entries)}))
    return load_connectors(f)


def test_problems_name_each_gap(tmp_path):
    c = load(tmp_path, GOOD, VAGUE)
    assert publish_problems(c["crm"]) == []
    got = publish_problems(c["vague"])
    assert [p.split(":")[0] for p in got] == ["description", "params.n.description", "params.n"]


@pytest.mark.parametrize("desc", ["", "Does stuff with the branch data here.", "TODO write the description of this tool."])
def test_empty_or_placeholder_description_is_a_problem(tmp_path, desc):
    assert publish_problems(load(tmp_path, {**GOOD, "description": desc})["crm"])


def test_bounded_number_with_described_param_passes(tmp_path):
    e = {**GOOD, "path": "/fx/{amount}", "params": {"amount": {"pattern": "[0-9.]+", "type": "number", "minimum": 0, "maximum": 1e6,
                                                               "description": "The amount in US dollars."}}}
    assert publish_problems(load(tmp_path, e)["crm"]) == []


def test_every_string_param_is_capped_in_the_schema_and_at_call(tmp_path):
    e = {**GOOD, "params": {"code": {"pattern": "[A-Z]+", "description": "The branch code, in capitals."}}}
    c = load(tmp_path, e)["crm"]
    spec = connector_spec("branch_hours", c)
    assert spec.input.model_json_schema()["properties"]["code"]["maxLength"] == STRING_MAX
    assert check_params(spec, c, {"code": "A" * STRING_MAX}) is not None
    assert check_params(spec, c, {"code": "A" * (STRING_MAX + 1)}) is None


@pytest.mark.parametrize("decl", [{"method": "POST"}, {"side_effect": "write"}, {"method": "delete"}])
def test_a_write_connector_stops_start_up(tmp_path, decl):
    """Connector tools are GET-only reads with no confirmation or idempotency key: a write declaration is refused, never run as a read."""
    with pytest.raises(ValueError):
        load(tmp_path, {**GOOD, **decl})
    assert load(tmp_path, {**GOOD, "method": "GET", "side_effect": "read"})["crm"]


def test_demo_connectors_pass():
    from pathlib import Path
    conns = load_connectors(Path(__file__).parent.parent / "seed" / "sample-bank" / "connectors.template.json")
    assert {k: publish_problems(c) for k, c in conns.items()} == {k: [] for k in conns}


@pytest.fixture
def env(tmp_path):
    cfg = ToolsConfig(load(tmp_path, GOOD, VAGUE))
    e = Env(tmp_path, tools=cfg)
    e.tools_cfg = cfg
    return e


def post(c, path, **body):
    return c.post(path, json=body or None, headers=c.h)


def test_create_on_a_vague_connector_is_refused_with_reasons_and_audited(env):
    a = env.admin
    r = post(a, "/api/tools", name="vague_lookup", title="Vague", connector="vague")
    assert r.status_code == 422 and r.json()["error"]["code"] == "tool_checklist_failed"
    assert any(x["action"] == "tools.create" and x["outcome"] == "refused" and x["reason"] == "tool_config_invalid" for x in env.audit.rows)
    assert post(a, "/api/tools", name="branch_hours", title="Branch hours", connector="crm").status_code == 201


def test_a_draft_without_a_connector_cannot_be_approved(env):
    a = env.admin
    assert post(a, "/api/tools", name="branch_later", title="Later").status_code == 201
    r = post(a, "/api/tools/branch_later/approve")
    assert r.status_code == 422 and r.json()["error"]["code"] == "tool_checklist_failed"
    assert next(t for t in a.get("/api/tools").json()["items"] if t["name"] == "branch_later")["state"] == "draft"


def test_each_step_rechecks_the_connector(env):
    """The owner file can change between steps: activate re-reads the checklist, so a tool never goes live on a vague connector."""
    a = env.admin
    assert post(a, "/api/tools", name="branch_hours", title="Branch hours", connector="crm").status_code == 201
    assert post(a, "/api/tools/branch_hours/approve").status_code == 200
    from dataclasses import replace
    conns = env.tools_cfg.connectors
    conns["crm"] = replace(conns["crm"], description="")
    r = post(a, "/api/tools/branch_hours/canary")
    assert r.status_code == 422 and r.json()["error"]["code"] == "tool_checklist_failed"
