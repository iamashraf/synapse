from dataclasses import replace

from test_studio_agent import body

from synapse import specialists
from synapse.prompts.registry import read_raw
from synapse.prompts.render import frozen_sections
from synapse.studio import activeset as A
from synapse.studio import catalogue
from synapse.studio.blocks.agent import AgentDef, validate_agent
from synapse.studio.compose import compose_studio

# Named lost_card_studio: the built-in names are reserved, so the golden cannot reuse the name lost_card.
LOST_CARD = AgentDef(**body(
    name="lost_card_studio", title="Lost or stolen card", purpose="Helps a caller whose card is lost or stolen.",
    prompt={"role": "You help a caller whose bank card is lost or stolen. If the caller offers to say a PIN aloud, say only: "
                    "Please use the on-screen keypad.",
            "style": "", "tool_notes": {"list_cards": "Name a card by its type and last four digits, never by its handle."}},
    grants=["list_cards", "request_freeze", "recall_memory"], guardrail=None, policies=[], knowledge_tags=[], routing={
        "menu": "lost or stolen cards", "intents_yes": ["lost my card", "stolen card", "freeze my card", "card was taken",
                                                          "cannot find my card"],
        "intents_no": ["open an account", "check balance", "change address"], "queue": "cards_q"},
    entry_tier="strong_verified"))
SET = A.builtin_activeset()


def test_lost_card_definition_equals_registry_row():
    row = specialists.get("lost_card")
    impls = [catalogue.get(SET.tools[g][1].impl) for g in LOST_CARD.grants]
    granted = frozenset().union(*(i.call_actions for i in impls))
    # demo2's account and replacement-card actions have no Impl the golden could grant yet (67 to add, then grant here)
    assert specialists.allowed_actions("lost_card") - granted == {
        "get_balance", "list_transactions", "open_dispute", "request_order_card", "confirm_order_card", "order_card"}
    assert granted <= specialists.allowed_actions("lost_card")
    assert LOST_CARD.entry_tier == row.tier and LOST_CARD.routing.menu == row.menu


def test_lost_card_composed_text_contains_every_v005_frozen_section():
    composed = compose_studio(LOST_CARD, {n: td for n, (_, td) in SET.tools.items()})
    mine = frozen_sections(composed.raw)
    assert all(s in mine for s in frozen_sections(read_raw("lost_card", "v005")))


def test_lost_card_definition_validates_with_no_issue():
    assert validate_agent(LOST_CARD, replace(SET, queues=frozenset({"cards_q"})).directory()) == []


def test_front_door_is_not_defineable():
    d = SET.directory()
    for name in ("front_door", "lost_card"):
        assert "name_reserved" in {i.code for i in validate_agent(LOST_CARD.model_copy(update={"name": name}), d)}
