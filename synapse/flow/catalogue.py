"""What a flow may name: tools, fixed-line ids and runnable actions. Plain data, no worker import.

Task 6 checks the catalogue against the agent classes and the line texts, so it cannot drift from the code."""
from dataclasses import dataclass

from synapse import specialists


@dataclass(frozen=True)
class Tool:
    name: str
    agents: frozenset[str]  # the agents that implement this tool
    call_actions: frozenset[str]  # the call-state actions the tool runs

    @property
    def state_changing(self) -> bool:
        """Derived, never set by hand: a tool that runs any action call-state lists as state-changing is one."""
        return bool(self.call_actions & specialists.STATE_CHANGING)


@dataclass(frozen=True)
class Catalogue:
    tools: tuple[Tool, ...]
    line_ids: frozenset[str]  # ids only; the worker maps an id to its text
    runnable_actions: frozenset[str]  # actions call-state itself may run in an `action` step

    def tool(self, name: str) -> Tool | None:
        return next((t for t in self.tools if t.name == name), None)


DEFAULT = Catalogue(
    tools=(
        Tool("check_verification", frozenset({"front_door"}), frozenset()),
        Tool("list_cards", frozenset({"lost_card"}), frozenset({"list_cards"})),
        Tool("recall_memory", frozenset({"lost_card"}), frozenset()),
        Tool("request_freeze", frozenset({"lost_card"}), frozenset({"request_freeze", "confirm_freeze", "freeze_card"})),
    ),
    line_ids=frozenset({"GREETING", "BACK_AT_MENU", "KEYPAD_ENTRY", "HOP_LIMIT", "TRANSFER_NOT_POSSIBLE",
                        "FREEZE_NOT_CONFIRMED", "MODEL_TROUBLE", "MODEL_CLOSING"}),
    runnable_actions=frozenset({"list_cards"}),
)
