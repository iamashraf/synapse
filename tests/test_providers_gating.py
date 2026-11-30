"""Step 9 of the start-up check: the active prompt of an agent must be gated for the model that will run it."""
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from synapse.prompts.registry import gated_models, load_registry
from synapse.providers.__main__ import main
from synapse.providers.config import ProvidersConfig, load_config
from synapse.providers.gating import gate_status
from synapse.providers.registry import Providers, RoleUnavailable
from synapse.providers.roles import role_names_valid
from synapse.workers import providers_wiring as pw

ROOT = Path(__file__).resolve().parent.parent
HAIKU = {"kind": "anthropic-login", "model": "claude-haiku-5-5"}
OTHER = {"kind": "anthropic-login", "model": "claude-opus-5-5"}


def providers(roles=None, env=None):
    cfg = {"default": "claude", "providers": {"claude": HAIKU, "opus": OTHER}, "roles": roles or {}}
    return Providers(ProvidersConfig.model_validate(cfg), env=env or {})


def active(agent):
    return next(k for k, v in load_registry().agents[agent].versions.items() if v.state == "active")


def test_default_config_every_active_prompt_is_gated():
    p = Providers(load_config(), env={})
    served = [a for a, e in load_registry().agents.items() if any(v.state == "active" for v in e.versions.values())]
    for agent in served:  # candidate-only agents (the observers) have nothing active to gate
        assert gate_status(agent, "claude", p).gated
    voice = [a for a in served if role_names_valid(f"voice.{a}")]  # an active observer has an observer.<name> role, not a voice one
    assert p.startup_check(["voice"], agents=voice).failed() == {}


def test_an_agent_with_no_active_version_is_not_gated_rather_than_an_error(monkeypatch):
    candidate_only = SimpleNamespace(versions={"v001": SimpleNamespace(state="candidate")})
    monkeypatch.setattr("synapse.providers.gating.load_registry",
                        lambda root, agent=None: SimpleNamespace(agents={"quality": candidate_only}))
    s = gate_status("quality", "claude", Providers(load_config(), env={}))
    assert not s.gated and "no active prompt version" in s.message


def test_switching_lost_card_to_another_model_makes_it_not_gated_and_the_role_refused():
    p = providers(roles={"voice.lost_card": {"provider": "opus"}})
    report = p.startup_check(["voice"], agents=["front_door", "lost_card"])
    assert report.ok("voice.front_door")
    assert report.reasons("voice.lost_card") == [
        f"lost_card: active prompt {active('lost_card')} is NOT GATED FOR MODEL claude-opus-5-5 (provider opus). "
        "Run: python -m synapse.evals.regate lost_card --provider opus"]


def test_not_gated_message_names_the_exact_regate_command():
    st = gate_status("front_door", "opus", providers())
    assert not st.gated and st.model == "claude-opus-5-5" and st.version == active("front_door")
    assert st.message.endswith("Run: python -m synapse.evals.regate front_door --provider opus")


def test_front_door_not_gated_stops_the_worker_start():
    with pytest.raises(RoleUnavailable) as e:
        pw.check_providers(providers(roles={"voice": {"provider": "opus"}}))
    assert "NOT GATED FOR MODEL claude-opus-5-5" in str(e.value) and e.value.role == "voice.front_door"


def test_ungated_override_allows_only_the_named_agent_and_is_reported(caplog):
    caplog.set_level(logging.WARNING)
    p = providers(roles={"voice": {"provider": "opus"}}, env={"SYNAPSE_UNGATED_AGENTS": "lost_card, nobody"})
    report = p.startup_check(["voice"], agents=["front_door", "lost_card"])
    assert report.ok("voice.lost_card") and not report.ok("voice.front_door")
    assert "agent lost_card runs on an ungated model (override)" in caplog.text
    assert "front_door runs on an ungated" not in caplog.text
    rows = {r["role"]: r for r in p.public_status()}
    assert "lost_card" in rows["voice"]["prompt"] and "UNGATED (override)" in rows["voice"]["prompt"]
    assert rows["voice"]["prompt"].count("UNGATED (override)") == 1


def test_ungated_override_cannot_come_from_the_config_file_or_compose():
    cfg = {"default": "claude", "providers": {"claude": HAIKU}, "ungated_agents": ["lost_card"]}
    with pytest.raises(ValidationError):
        ProvidersConfig.model_validate(cfg)
    for f in ("deploy/providers.toml", "deploy/compose.yaml", "scripts/stack.sh"):
        assert "SYNAPSE_UNGATED_AGENTS" not in (ROOT / f).read_text(), f


def test_fallback_entry_must_be_gated_for_the_agent():
    p = providers(roles={"voice": {"provider": "claude", "fallback": ["opus"]}})
    report = p.startup_check(["voice"], agents=["lost_card"])
    (why,) = report.reasons("voice.lost_card")
    assert why.startswith("fallback opus: lost_card: active prompt") and "NOT GATED FOR MODEL claude-opus-5-5" in why
    with pytest.raises(RoleUnavailable):
        pw.check_providers(p)  # the front door has the same fallback: the worker does not start


def test_status_shows_not_gated_for_model(capsys):
    p = providers(roles={"voice.lost_card": {"provider": "opus"}})
    assert main(["status"], providers=p) == 0
    out = capsys.readouterr().out
    lost = next(line for line in out.splitlines() if line.startswith("voice.lost_card"))
    assert f"prompt: {active('lost_card')} NOT GATED FOR claude-opus-5-5" in lost
    assert f"front_door {active('front_door')} gated" in next(line for line in out.splitlines() if line.startswith("voice "))


def test_a_stale_registry_is_not_gated(tmp_path):
    st = gate_status("front_door", "claude", providers(), root=tmp_path)
    assert not st.gated and "not usable" in st.message


def test_gated_models_rules():
    reg = load_registry()
    seed = reg.agents["front_door"].versions["v001"]
    assert gated_models(seed) == {"claude-haiku-5-5"}  # a recorded seed: legacy only
    promoted = reg.agents["front_door"].versions[active("front_door")]
    assert gated_models(promoted) == {"claude-haiku-5-5"}  # a gate written before reports named a model
    assert gated_models(promoted.model_copy(update={"gate": {**promoted.gate, "model": "m1"},
                                                    "model_gates": {"m2": {"decision": "promote"},
                                                                    "m3": {"decision": "reject"}}})) == {"m1", "m2"}
    # only an un-parented seed counts for the legacy model: a version with a reject gate and no seed counts for none
    plain = promoted.model_copy(update={"gate": {**promoted.gate, "decision": "reject"}, "seed": None, "model_gates": {}})
    assert gated_models(plain) == set()
    assert gated_models(plain.model_copy(update={"seed": seed.seed, "parent": "v001"})) == set()  # a seed with a parent is no seed
