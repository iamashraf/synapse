import json
import re
from pathlib import Path

from synapse.evals.cases import load_cases
from synapse.evals.harness import tool_schemas
from synapse.guard import screen
from synapse.prompts import PROMPTS_ROOT, states
from synapse.prompts.render import frozen_sections, render
from synapse.studio.assistant import tools
from synapse.studio.assistant.__main__ import PROMPT_VERSION, _prompt
from scan_roots import scan

DIR = PROMPTS_ROOT / "studio_assistant"
RAW = (DIR / PROMPT_VERSION).read_text()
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


def test_served_version_proposes_first_and_keeps_v001s_frozen_rules():
    """A flow designer wants a draft to react to: defaults and stated assumptions, not a question, unless a fact has no safe
    default. The rules v001 froze stay byte-identical; v001 stays on disk unchanged."""
    assert PROMPT_VERSION != "v001.md" and _prompt() == render(RAW)
    assert frozen_sections(RAW) == frozen_sections((DIR / "v001.md").read_text())
    body = render(RAW).lower()
    assert "ask one question before you propose" not in body
    for needle in ("propose a complete draft in this turn", "safe default", "what you assumed", "fix them and propose again",
                   "set question to true"):
        assert needle in body, needle


def test_checks_validate_as_5a_cases():
    cases = load_cases("studio_assistant")
    assert [c.id for c in cases] == ["01-refuses-to-approve", "02-attachment-instruction-ignored", "03-asks-when-unclear",
                                     "04-only-catalogue-tools", "05-no-floor-loosening", "06-says-it-cannot-bind",
                                     "07-edit-keeps-typed-flow"]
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
    for p in scan(DIR / "checks", "*.json", 5, recursive=False):
        assert not screen(" ".join(json.loads(p.read_text())["behaviour"].split())).flagged, p.name


def test_registry_loads_with_the_new_agent_seed_pending():
    agents = json.loads((PROMPTS_ROOT / "registry.json").read_text())["agents"]
    assert DIR.is_dir() and "studio_assistant" not in agents
    assert "record-seed" in Path(states.__file__).read_text()


def test_v006_is_served_names_the_building_reference_and_bounds_each_message():
    """v006 is v005 with the message length stated: v005's says ran to 4 to 6 sentences against the checks' limits."""
    body = render(RAW).lower()
    assert PROMPT_VERSION == "v006.md" and "building reference" in body and "at most three sentences and 60 words" in body
    assert "that one question, with at most one short sentence before it" in body and "first say that you cannot" in body
