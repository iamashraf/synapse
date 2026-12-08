"""Two per-agent model roles for the tests of that machinery: no agent has its own entry until roles come from definitions (P2)."""
import pytest
from registry_fixture import VOICE_PROMPTS

from synapse.prompts.registry import PROMPTS_ROOT, load_registry
from synapse.providers import gating, roles


@pytest.fixture(autouse=True)
def second_agent(monkeypatch):
    monkeypatch.setattr(gating, "load_registry", lambda root, agent=None: load_registry(VOICE_PROMPTS if root == PROMPTS_ROOT and agent in (None, "front_door", "lost_card") else root, agent))
    monkeypatch.setattr(roles, "names", lambda: frozenset({"front_door", "lost_card"}))
