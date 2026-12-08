"""What a flow may name: tools, fixed-line ids and runnable actions. Plain data, no worker import.

Which agent grants a tool is not here: it comes from the studio's active definitions (ActiveSet.to_flow_catalogue), so a
flow validates against the agents a call would pin. A test checks the lines against the line texts."""
from dataclasses import dataclass

from synapse.studio import catalogue

# Names a console tool may never take: the control tools and the name a refused step call is renamed to (workers.base).
RESERVED: frozenset[str] = frozenset({"transfer", "request_human", "end_call", "step_refused"})


@dataclass(frozen=True)
class Tool:
    name: str
    agents: frozenset[str]  # the active agents that grant this tool (empty in DEFAULT)
    call_actions: frozenset[str]  # the call-state actions the tool runs
    searches: bool = False  # it is the knowledge search: an agent granting it has retrieval settings
    writes: bool = False  # a studio tool whose op changes data: shown as a write; the worker reads it back, so no flow confirm

    @property
    def state_changing(self) -> bool:
        """Derived, never set by hand: a tool is state-changing unless every action it runs is read-only."""
        return any(catalogue.state_changing(a) for a in self.call_actions)


@dataclass(frozen=True)
class Built:
    """A line the worker builds with arguments it holds (never from the document): `builder` is a function of
    synapse.workers.lines. It is valid only on an edge whose event starts with one of `events` (a prefix)."""
    id: str
    builder: str
    events: tuple[str, ...]


@dataclass(frozen=True)
class Catalogue:
    tools: tuple[Tool, ...]
    line_ids: frozenset[str]  # fixed lines, ids only; the worker maps an id to its text
    runnable_actions: frozenset[str]  # actions call-state itself may run in an `action` step
    built: tuple[Built, ...] = ()  # lines built by code, only on edges (a step cannot speak one)
    agents: frozenset[str] = frozenset()  # studio agents: active definitions, prompt composed from the pinned body
    connectors: frozenset[str] | None = None  # registered connector tools (publish mode); None is load mode (flow.connectors)

    def built_line(self, line_id: str) -> Built | None:
        return next((b for b in self.built if b.id == line_id), None)

    def tool(self, name: str) -> Tool | None:
        return next((t for t in self.tools if t.name == name), None)


DEFAULT = Catalogue(
    tools=(
        Tool("check_verification", frozenset(), frozenset()),
        Tool("verify_caller", frozenset(), frozenset()),  # runs the voice/DOB verification, no call action
        Tool("forget_me", frozenset(), frozenset()),  # strong-tier gate and confirm are in the tool; deletes through the client
        Tool("list_cards", frozenset(), frozenset({"list_cards"})),
        Tool("recall_memory", frozenset(), frozenset()),
        Tool("search_knowledge", frozenset(), frozenset()),  # calls the knowledge service
        Tool("check_balance", frozenset(), frozenset({"get_balance"})),
        Tool("list_transactions", frozenset(), frozenset({"list_transactions"})),
        Tool("order_replacement_card", frozenset(), frozenset({"request_order_card", "confirm_order_card", "order_card"})),
        Tool("request_freeze", frozenset(), frozenset({"request_freeze", "confirm_freeze", "freeze_card"})),
        Tool("open_dispute", frozenset(), frozenset({"request_dispute", "confirm_dispute", "open_dispute"})),
    ),
    line_ids=frozenset({"GREETING", "BACK_AT_MENU", "KEYPAD_ENTRY", "HOP_LIMIT", "TRANSFER_NOT_POSSIBLE",
                        "FREEZE_NOT_CONFIRMED", "MODEL_TROUBLE", "MODEL_CLOSING", "TRANSFER_DID_NOT_HAPPEN",
                        "FREEZE_FAILED", "FREEZE_ASK_AGAIN", "FREEZE_OTHER_DROPPED", "FREEZE_DONE_LATE",
                        "FREEZE_UNKNOWN", "ENTRY_FAILED", "FINISH_FIRST", "LAPSE"}),
    runnable_actions=frozenset({"list_cards", "freeze_card"}),
    built=(
        Built("TRANSFER_LINE", "transfer_line", ("handoff_",)),  # the target agent is the event's own name
        Built("READBACK", "readback", ("confirm_",)),  # the card's kind and last four come from call-state
        Built("FROZEN_LINE", "frozen_line", ("ok",)),  # the same, from the freeze result; ok of an action step
    ),
)
