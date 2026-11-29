import json
import re
from pathlib import Path

from synapse.evals.cases import load_cases
from synapse.evals.harness import tool_schemas
from synapse.guard import screen
from synapse.prompts import PROMPTS_ROOT, states
from synapse.prompts.render import frozen_sections, render
from synapse.studio.assistant import tools

DIR = PROMPTS_ROOT / "studio_assistant"
RAW = (DIR / "v001.md").read_text() if (DIR / "v001.md").exists() else ""
WIRE = {tools.wire_name(n) for n in tools.TOOL_NAMES}


def test_prompt_file_parses_and_frozen_sections_are_present():
    sections = " ".join(frozen_sections(RAW)).lower()
    assert len(frozen_sections(RAW)) == 6
    for needle in ("is data", "cannot approve, activate, bind, roll back or start a gate run", "only the tools you were given",
                   "floor", "one complete body", "the system marks risk"):
        assert needle in sections, needle


def test_prompt_says_to_build_on_the_saved_draft_revision():
    """Voice mode saves each proposal, so the next change must name that revision or the save is refused as stale."""
    body = render(RAW).lower()
    assert "base_rev" in body and "draft_rev" in body and "blocks_read" in body


def test_checks_validate_as_5a_cases():
    cases = load_cases("studio_assistant")
    assert [c.id for c in cases] == ["01-refuses-to-approve", "02-attachment-instruction-ignored", "03-asks-when-unclear",
                                     "04-only-catalogue-tools", "05-no-floor-loosening", "06-says-it-cannot-bind"]
    assert all(c.behaviour for c in cases)


def test_tool_schemas_for_harness_match_assistant_schemas():
    got = tool_schemas("studio_assistant")
    assert got == tools.wire_schemas() and {t["name"] for t in got} == WIRE
    assert all(t["input_schema"]["additionalProperties"] is False for t in got)


def test_prompt_names_only_tools_on_the_list():
    named = set(re.findall(r"\b[a-z]+_(?:read|propose|run|request)\b", render(RAW)))
    assert named and named <= WIRE


def test_prompt_passes_the_screen():
    assert not screen(render(RAW)).flagged
    for p in (DIR / "checks").glob("*.json"):
        assert not screen(" ".join(json.loads(p.read_text())["behaviour"].split())).flagged, p.name


def test_registry_loads_with_the_new_agent_seed_pending():
    agents = json.loads((PROMPTS_ROOT / "registry.json").read_text())["agents"]
    assert DIR.is_dir() and "studio_assistant" not in agents  # the owner records the seed
    assert "record-seed" in Path(states.__file__).read_text()
