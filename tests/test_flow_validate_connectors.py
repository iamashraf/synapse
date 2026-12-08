import json
from dataclasses import replace

import pytest

from flow_fixtures import mutate
from synapse.flow.catalogue import DEFAULT
from synapse.flow.connectors import ConnectorExportError, publish_catalogue, registered_names
from synapse.flow.validate import validate_policy
from seeded import CATALOGUE


def issues(doc, cat):
    return [(i.code, i.step) for i in validate_policy(doc, cat)]


def listing(*names, step="lost_card"):
    return mutate(lambda d: d["steps"][step]["tools"].extend(names))


def export(tmp_path, tools):
    f = tmp_path / "tools-export.json"
    f.write_text(json.dumps({"exported_at": 0, "tools": tools}))
    return f


def test_registered_connector_validates_on_any_agent_step():
    cat = replace(CATALOGUE, connectors=frozenset({"weather_now"}))
    for step in ("front", "lost_card"):
        assert issues(listing("weather_now", step=step), cat) == []


def test_unknown_name_fails_publish_passes_load():
    assert issues(listing("weather_now"), replace(CATALOGUE, connectors=frozenset())) == [("unknown_tool", "lost_card")]
    assert issues(listing("weather_now"), CATALOGUE) == []


def test_load_mode_refuses_reserved_and_front_door():
    got = issues(listing("transfer", "verify_caller"), CATALOGUE)
    assert got == [("unknown_tool", "lost_card"), ("tool_not_for_agent", "lost_card")]


def test_load_mode_refuses_a_builtin_or_planned_name_missing_from_the_catalogue():
    cat = replace(CATALOGUE, tools=tuple(t for t in CATALOGUE.tools if t.name not in ("check_balance", "open_dispute")))
    assert issues(listing("check_balance", "open_dispute"), cat) == [("unknown_tool", "lost_card")] * 2


def test_publish_catalogue_modes(tmp_path):
    f = export(tmp_path, [{"name": "weather_now", "state": "draft"}])
    assert publish_catalogue(DEFAULT, env={"TOOLS_EXPORT": str(f)}).connectors == {"weather_now"}
    assert publish_catalogue(DEFAULT, env={}).connectors == frozenset()
    assert publish_catalogue(DEFAULT, env={}, required=False) is DEFAULT
    with pytest.raises(ConnectorExportError):
        publish_catalogue(DEFAULT, env={"TOOLS_EXPORT": str(tmp_path / "missing.json")}, required=False)


def test_registered_names_reads_any_state(tmp_path):
    f = export(tmp_path, [{"name": n, "connector": "weather", "state": s} for n, s in
                          (("a_draft", "draft"), ("b_canary", "canary"), ("c_live", "active"), ("d_off", "disabled"))])
    assert registered_names(f) == {"a_draft", "b_canary", "c_live", "d_off"}


@pytest.mark.parametrize("body", [None, "{not json", json.dumps({"exported_at": 0}), json.dumps({"tools": [{"state": "x"}]}),
                                  json.dumps({"tools": "weather_now"}), json.dumps([1])])
def test_unreadable_export_raises(tmp_path, body):
    f = tmp_path / "tools-export.json"
    if body is not None:
        f.write_text(body)
    with pytest.raises(ConnectorExportError):
        registered_names(f)
