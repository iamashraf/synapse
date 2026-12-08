"""Demo-2 draft case flows: each loads and passes the static validator and the edge walk. Not published or bound."""
import pytest

from synapse.flow import simulate, store
from synapse.flow.catalogue import DEFAULT
from synapse.flow.model import AgentStep
from synapse.flow.validate import validate
from seeded import CATALOGUE


@pytest.mark.parametrize("name", ["product_line", "chat_to_call_line"])
def test_demo2_draft_validates(name):
    doc = store.read(name, "v001", store.FLOWS_ROOT)
    assert validate(doc, CATALOGUE).issues == ()
    walked = simulate.walk(doc, DEFAULT)
    assert walked.issues == [] and walked.edges == walked.edges_covered
    tools = {t for s in doc.steps.values() if isinstance(s, AgentStep) for t in s.tools}
    assert "check_verification" not in tools


def test_account_line_is_read_only_with_verify_caller():
    doc = store.read("account_line", "v001", store.FLOWS_ROOT)
    assert validate(doc, CATALOGUE).issues == ()
    walked = simulate.walk(doc, DEFAULT)
    assert walked.issues == [] and walked.edges == walked.edges_covered
    tools = {t for s in doc.steps.values() if isinstance(s, AgentStep) for t in s.tools}
    assert tools == {"check_verification", "verify_caller", "check_balance", "list_transactions"}
    assert not any(s.type == "confirm" for s in doc.steps.values())
