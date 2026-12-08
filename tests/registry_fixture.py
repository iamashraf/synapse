"""A registry the tests own: two seed-only agents (front_door, lost_card) with their own copies of the shared rules,
v001 files and prompt checks under tests/fixtures/prompts. It does not change when the real prompts are promoted.

The registry.json is built from the registry's own SeedRecord, so it cannot drift from what the code accepts. Every
later state (candidate, gated active, rollback) is reached with the registry's own functions inside each test."""
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from synapse.prompts.registry import Registry, Transition, VersionEntry, seed_record, system_prompt
from synapse.prompts.states import record_measurement, token_input_sha256

FIXTURE_PROMPTS = Path(__file__).parent / "fixtures" / "prompts"
# front_door's prompt history as last shipped, before it became a definition: what the prompt-gate machinery is tested on
VOICE_PROMPTS = Path(__file__).parent / "fixtures" / "voice_prompts"
AT = "2026-01-01T00:00:00Z"
SEED_TOKENS = {"front_door": 800, "lost_card": 1200}


def build_fixture_registry(root: Path) -> Path:
    shutil.copytree(FIXTURE_PROMPTS, root)
    agents = {}
    for agent in SEED_TOKENS:
        entry = VersionEntry(parent=None, run="seed", scores={}, token_count=None, state="active", state_changed_at=AT,
                             replaced=None, gate=None, seed=seed_record(agent, "v001", root))
        agents[agent] = {"versions": {"v001": entry.model_dump()},
                         "transitions": [Transition(version="v001", from_state=None, to_state="active", at=AT,
                                                    reason="seed: fixture").model_dump()]}
    Registry.model_validate({"agents": agents})
    (root / "registry.json").write_text(json.dumps({"agents": agents}, indent=2))
    for agent, count in SEED_TOKENS.items():
        record_measurement(agent, "v001", token_count=count, root=root,
                           token_input_sha256=token_input_sha256(agent, system_prompt(agent, "v001", root).text))
    return root


@pytest.fixture(autouse=True)
def _tightened_risk_table(tmp_path, monkeypatch):
    """The shipped table is single-person (all R0). These tests cover the tightened path: the table an
    operator gets by setting the caller-facing types back to R1."""
    from synapse.studio import lifecycle
    t = {k: "R1" for k in ("agent.new", "agent.edit", "agent.after_disable", "tool.edit", "tool.after_disable", "guardrail.edit",
                           "guardrail.after_disable", "policy.edit", "policy.after_disable", "binding.bind", "binding.rebind")}
    t.update({k: "R0" for k in ("flow.new", "flow.edit", "flow.after_disable", "rollback")})
    p = tmp_path / "tight_risk_table.json"
    p.write_text(json.dumps(t))
    monkeypatch.setattr(lifecycle, "RISK_TABLE_PATH", p)
