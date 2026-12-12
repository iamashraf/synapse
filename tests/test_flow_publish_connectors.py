import json
from dataclasses import replace

import pytest

from console_fixtures import Env, example_graph
from flow_fixtures import EXAMPLE
from flow_registry_fixtures import ACTOR, CHANNEL, add, clock, publish, roots
from synapse.flow import store
from synapse.flow.store import PublishRefused
from seeded import CATALOGUE

TOOLS = "tools: [list_cards, request_freeze, recall_memory]"


def listing(name: str) -> str:
    assert TOOLS in EXAMPLE
    return EXAMPLE.replace(TOOLS, f"tools: [list_cards, request_freeze, recall_memory, {name}]")


@pytest.fixture
def exported(tmp_path, monkeypatch):
    f = tmp_path / "tools-export.json"
    f.write_text(json.dumps({"exported_at": 0, "tools": [{"name": "weather_now", "connector": "weather", "state": "canary"}]}))
    monkeypatch.setenv("TOOLS_EXPORT", str(f))
    return f


def test_publish_refuses_an_unregistered_connector(tmp_path, exported):
    root, prompts = roots(tmp_path)
    with pytest.raises(PublishRefused) as e:
        add(root, prompts, listing("ghost_tool"))
    assert [i.code for i in e.value.issues] == ["unknown_tool"]
    assert add(root, prompts, listing("weather_now")).version == "v001"


def test_publish_refused_when_export_unreadable(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOLS_EXPORT", str(tmp_path / "missing.json"))
    root, prompts = roots(tmp_path)
    for text in (EXAMPLE, listing("weather_now")):
        with pytest.raises(PublishRefused) as e:
            add(root, prompts, text)
        assert e.value.reasons == ("tools_export_unreadable",)
    assert not root.exists()


def test_publish_without_an_export_registers_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("TOOLS_EXPORT", raising=False)
    root, prompts = roots(tmp_path)
    with pytest.raises(PublishRefused):
        add(root, prompts, listing("weather_now"))
    assert add(root, prompts).version == "v001"


def test_load_registry_accepts_unregistered_name(tmp_path, monkeypatch):
    monkeypatch.delenv("TOOLS_EXPORT", raising=False)
    root, prompts = roots(tmp_path)
    cat = replace(CATALOGUE, connectors=frozenset({"ghost_tool"}))
    add(root, prompts, listing("ghost_tool"), cat=cat)
    store.publish("lost_card_line", "v001", actor=ACTOR, channel=CHANNEL, approval=None, reason="ready", now=clock, root=root, cat=cat)
    assert store.load_registry(root).flows["lost_card_line"].versions["v001"].state == "active"


def check(env, name):
    g = example_graph()
    next(n for n in g["nodes"] if n["id"] == "lost_card")["tools"].append(name)
    return env.admin.post("/api/flows/validate", json={"graph": g}, headers=env.admin.h).json()


def test_console_check_uses_publish_mode(tmp_path, exported, monkeypatch):
    env = Env(tmp_path)
    assert check(env, "weather_now")["ok"] is True
    assert [i["code"] for i in check(env, "ghost_tool")["issues"]] == ["unknown_tool"]
    monkeypatch.setenv("TOOLS_EXPORT", str(tmp_path / "missing.json"))
    assert [i["code"] for i in check(env, "weather_now")["issues"]] == ["tools_export_unreadable"]


def test_publish_refuses_a_connector_removed_since_add(tmp_path, monkeypatch):
    """add_candidate saw the tool registered; the export lost it before publish: the gate runs in publish mode too."""
    root, prompts = roots(tmp_path)
    monkeypatch.delenv("TOOLS_EXPORT", raising=False)
    add(root, prompts, listing("weather_now"), cat=replace(CATALOGUE, connectors=frozenset({"weather_now"})))
    with pytest.raises(PublishRefused):
        publish(root, prompts, "v001")
