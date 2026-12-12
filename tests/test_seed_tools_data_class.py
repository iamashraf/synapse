"""Every seeded tool body passes the studio's draft gate on the data class: each result field names one, and a public field
sits only on a read-only tool open to the unverified tier."""
import json
from pathlib import Path

import pytest

from synapse.studio.blocks.tool import ToolDef, validate_tool

SEEDS = sorted((Path(__file__).parent.parent / "seed").rglob("tool/*.json"))
CODES = {"data_class_required", "public_field_not_allowed"}


def test_the_seed_tools_are_found():
    assert len(SEEDS) >= 18


@pytest.mark.parametrize("path", SEEDS, ids=lambda p: "/".join(p.parts[-4:]))
def test_a_seed_tool_passes_the_data_class_gate(path):
    td = ToolDef.model_validate(json.loads(path.read_text()))
    assert [i for i in validate_tool(td, new=True) if i.code in CODES] == []
