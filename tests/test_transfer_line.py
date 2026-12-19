"""The line a transfer says is the target agent's own transfer_line, short enough not to hold up the new agent's answer;
an agent that sets none gets a short line naming its title."""
import json
import shutil

import pytest

import seeded
from synapse.entry_agent import FRONT_DOOR
from synapse.studio.load_agent import load_agent
from synapse.workers import lines, pinned

# The old 76-character cards line measured 3.2 to 3.3 s of audio live (2026-12-18 latency step back): about 0.042 s a character.
SECONDS_PER_CHAR = 3.25 / 76
TARGETS = ("front_door", "general_help", "lost_card", "products_loans")


@pytest.mark.parametrize("name", TARGETS)
def test_each_seed_target_sets_a_short_line_that_is_spoken_on_a_transfer_to_it(name):
    line = seeded.activeset().agents[name][1].transfer_line
    load_agent(name)
    assert line and lines.transfer_line(name) == line and lines.line_id(line) == "transfer"
    assert len(line) * SECONDS_PER_CHAR <= 1.6, (line, len(line))
    assert "team for" not in line  # no menu recital


@pytest.fixture
def custom_seed(tmp_path):
    """A copy of the seed where `edit(body)` changes lost_card; the real seed is pinned again afterwards."""
    root = tmp_path / "seed"
    shutil.copytree(seeded.SEED, root)
    path = root / "agent" / "lost_card.json"

    def edit(change):
        body = json.loads(path.read_text())
        change(body)
        path.write_text(json.dumps(body))
        load_agent("lost_card", root)
    yield edit
    load_agent("lost_card")


def test_a_configured_line_is_the_one_spoken_and_is_known_as_the_transfer(custom_seed):
    custom_seed(lambda b: b.update(transfer_line="One moment, connecting you to the team."))
    assert lines.transfer_line("lost_card") == "One moment, connecting you to the team."
    assert lines.line_id("One moment, connecting you to the team.") == "transfer"


def test_with_no_line_the_default_names_the_title(custom_seed):
    custom_seed(lambda b: b.pop("transfer_line"))
    assert lines.transfer_line("lost_card") == "Connecting you to the cards team."
    custom_seed(lambda b: b.update(title="Fraud team"))
    assert lines.transfer_line("lost_card") == "Connecting you to the fraud team."
    assert lines.line_id(lines.transfer_line("lost_card")) == "transfer"


def test_with_nothing_pinned_a_name_gets_the_default_and_the_front_door_the_menu_line(monkeypatch):
    monkeypatch.setattr(pinned, "_built", {})
    assert lines.transfer_line("not_pinned_team") == "Connecting you to the not pinned team."
    assert lines.transfer_line(FRONT_DOOR) == lines.MENU_TRANSFER == "Taking you back to the main menu."
    assert lines.line_id(lines.MENU_TRANSFER) == "transfer"
