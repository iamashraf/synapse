"""Call-state also requires the active definition to list a connector, and no seed lists one. For the tests of everything
after that check (tier, cap, breaker, fetch), the pinned definition lists whatever is asked. test_callstate_connector_gate
tests the check itself."""
import pytest

from synapse.policy.agent_view import AgentView


class _Every:
    def __contains__(self, name) -> bool:
        return True


@pytest.fixture(autouse=True)
def every_connector_granted(monkeypatch):
    monkeypatch.setattr(AgentView, "connectors", lambda self, agent: _Every())
