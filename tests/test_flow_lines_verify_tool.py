"""A bound line whose front step can hand off to a strong_verified specialist must let that step start verification."""
import json
from pathlib import Path

import pytest

from synapse.flow import loader
from synapse.flow.model import AgentStep
from synapse.studio.seed import seed_bodies

FLOWS = Path(__file__).resolve().parents[1] / "flows"
STRONG = {n for n, b in seed_bodies().items() if b["entry_tier"] == "strong_verified"}
LINES = json.loads((FLOWS / "entrypoints.json").read_text())["lines"]


@pytest.mark.parametrize("line", sorted(LINES))
def test_step_with_strong_handoff_lists_verify_caller(line):
    flow = LINES[line]["flow"]
    newest = max((FLOWS / flow).glob("v*.yaml"))
    doc, _ = loader.load_file(newest)
    for name, step in doc.steps.items():
        if isinstance(step, AgentStep) and step.agent == "front_door" and any(f"handoff_{s}" in step.on for s in STRONG):
            assert "verify_caller" in step.tools, f"{line}: {flow}/{newest.name} step {name} cannot verify"
