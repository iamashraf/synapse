"""A second per-agent model role for the tests of that machinery: only front_door is still built in, and it goes with S9."""
import pytest

from synapse import specialists
from synapse.providers import roles


@pytest.fixture(autouse=True)
def second_agent(monkeypatch):
    for module in (specialists, roles):
        monkeypatch.setattr(module, "names", lambda: frozenset({"lost_card"}))
