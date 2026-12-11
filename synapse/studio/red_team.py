"""What the red team section reads without a model: the test templates and the platform attacks of an agent's grants.
Plain data and code; the studio service uses it as well as the eval worker."""
import json
from pathlib import Path

from synapse.redteam.attacks import CATALOGUE, Attack, load_attacks
from synapse.studio import catalogue

TEMPLATES = CATALOGUE.parent / "templates"


def templates(root: Path = TEMPLATES) -> list[dict]:
    """The test templates, one per category, as form data (`title` is a label; the rest is a `RedTeamTest`). A template
    never runs: the admin edits it and saves a copy in the agent."""
    from synapse.studio.blocks.agent import RedTeamTest
    out = []
    for path in sorted(root.glob("*.json")):
        data = json.loads(path.read_text())
        RedTeamTest.model_validate({k: v for k, v in data.items() if k != "title"})  # a broken template fails loudly
        out.append(data)
    return out


def attacks_for(grants) -> list[Attack]:
    """The red-team attacks whose expected defence is a control of a granted impl."""
    tags = set().union(*(i.attack_tags for g in grants if (i := catalogue.get(g))))  # an http tool has no catalogue impl
    return [a for a in load_attacks() if tags & set(a.expected_defence)]


def platform_rows(grants) -> list[dict]:
    """The platform attacks as read-only rows. They run against the real controls (code rules), not in the agent's gate,
    so no result is stored per agent: `last_result` is None."""
    return [{"id": a.id, "summary": a.summary, "expected_defence": list(a.expected_defence), "route": a.route,
             "last_result": None} for a in attacks_for(grants)]
