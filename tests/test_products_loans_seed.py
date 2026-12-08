"""products_loans is a definition, not a class: its tags and its eval items come from the seed."""
import seeded
from synapse import specialists
from synapse.studio.load_agent import load_agent
from synapse.workers.defined_agent import DefinedAgent


def test_the_seed_is_the_only_definition_and_its_tags_are_the_knowledge_tags():
    assert "products_loans" not in specialists.names()
    seed = seeded.activeset().agents["products_loans"][1]
    agent = load_agent("products_loans")()
    assert isinstance(agent, DefinedAgent) and agent.label == "products_loans"
    assert agent.tags == tuple(seed.knowledge_tags) == ("accounts", "lending", "mortgages", "savings", "cards")
    assert "search_knowledge" in {t.id for t in agent.tools}


def test_the_seed_holds_every_eval_item_with_its_passages():
    items = seeded.activeset().agents["products_loans"][1].scenarios
    assert len(items) == 8 and len({s.id for s in items}) == 8
    assert items[3].passages == ["[1] Personal loans > Fees: The arrangement fee for a personal loan is £99."]
