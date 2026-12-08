from pathlib import Path

from synapse import entry_agent
from synapse.console import flows_api
from seeded import CATALOGUE

ROOT = Path(__file__).resolve().parents[1]


def test_front_door_shows_as_welcome_and_keeps_its_id():
    agents = {a["id"]: a["label"] for a in flows_api.catalogue(ROOT / "prompts", CATALOGUE)["agents"]}
    assert entry_agent.FRONT_DOOR == "front_door"
    assert agents["front_door"] == "Welcome"
    assert agents["lost_card"] == "Lost card"
