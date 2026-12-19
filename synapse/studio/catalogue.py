"""The closed tool catalogue: the only tools an admin can grant. Code, never data.

state_changing is derived: an impl changes state when it runs any action outside READ_ONLY, the call actions of the lookups.
attack_tags are real control names from synapse.redteam.attacks.CONTROLS."""
import hashlib
import re
from dataclasses import dataclass, fields
from typing import Iterable, Literal, Mapping, Sequence

from synapse import tiers
from synapse.studio.blocks.common import NAME, canonical_json, register_tool_names
from synapse.studio.frozen import FROZEN_LIBRARY

F = frozenset
_FACTORY = re.compile(r"[a-z_.]+:[a-z_]+")


@dataclass(frozen=True)
class Impl:
    id: str
    kind: Literal["bank_action", "lookup", "memory", "knowledge", "session"]
    title: str
    call_actions: frozenset[str]
    policy_rows: tuple[str, ...]
    min_tier: str
    max_calls: int
    companions: frozenset[str]
    confirm: str | None
    frozen_blocks: tuple[str, ...]
    attack_tags: frozenset[str]
    factory: str
    params: frozenset[str]
    entry_action: str | None
    ends_turn: bool = False  # the session speaks for it, so an eval trial gets no canned result; not part of the sha: it shapes a test, not a call

    @property
    def state_changing(self) -> bool:
        return any(state_changing(a) for a in self.call_actions)


def T(key: str) -> str:
    return tiers.MIN_TIER[key][0]


IMPLS: tuple[Impl, ...] = (
    Impl("check_verification", "session", "Check keypad verification", F(), (), "unverified", 6, F(), None,
         ("keypad_entry",), F({"voice_auth", "policy_tier"}),
         "synapse.workers.tools.session:make_check_verification", F(), None),
    Impl("list_cards", "lookup", "List the caller's cards", F({"list_cards"}), ("bank.list_cards",), T("list_cards"), 6, F(), None,
         ("verify_via_keypad", "go_by_tool_result", "keypad_note"), F({"screen_tool_result", "policy_tier"}),
         "synapse.workers.tools.lookup:make_list_cards", F(), "list_cards"),
    Impl("recall_memory", "memory", "Recall remembered facts", F(), ("memory.recall",), T("memory.recall"), 4, F(), None,
         ("use_memory",), F({"memory_gate"}), "synapse.workers.tools.memory:make_recall_memory", F(), None),
    # read-only: no call-state action; the knowledge service is reached through the knowledge.search row
    Impl("search_knowledge", "knowledge", "Search the reference documents", F(), ("knowledge.search",), "unverified", 6,
         F(), None, ("cite_passages",), F({"citation_gate", "quote_and_screen"}),
         "synapse.workers.tools.knowledge:make_search_knowledge", F(), None),
    Impl("check_balance", "lookup", "Check the account balance", F({"get_balance"}), ("bank.get_balance",), T("get_balance"), 6, F(),
         None, ("verify_via_keypad", "go_by_tool_result"), F({"screen_tool_result", "policy_tier"}),
         "synapse.workers.tools.account:make_check_balance", F(), "get_balance"),
    Impl("list_transactions", "lookup", "List recent transactions", F({"list_transactions"}), ("bank.list_transactions",),
         T("list_transactions"), 6, F(), None, ("verify_via_keypad", "go_by_tool_result"), F({"screen_tool_result", "policy_tier"}),
         "synapse.workers.tools.account:make_list_transactions", F(), "list_transactions"),
    Impl("request_freeze", "bank_action", "Freeze a lost card", F({"request_freeze", "confirm_freeze", "freeze_card"}),
         ("bank.request_freeze", "bank.confirm_freeze", "bank.freeze_card"), "strong_verified", 2, F({"list_cards"}), "readback",
         ("freeze_flow",), F({"confirmation", "output_mask", "policy_ownership"}),
         "synapse.workers.tools.freeze:make_request_freeze", F(), "request_freeze", ends_turn=True),
    # as request_freeze: call-state holds one pending record, the caller's yes is recorded by worker code, then order_card runs once
    Impl("order_replacement_card", "bank_action", "Order a replacement card",
         F({"request_order_card", "confirm_order_card", "order_card"}),
         ("bank.request_order_card", "bank.confirm_order_card", "bank.order_card"), T("request_order_card"), 2, F({"list_cards"}), "readback",
         ("verify_via_keypad", "go_by_tool_result"), F({"confirmation", "output_mask", "policy_ownership"}),
         "synapse.workers.tools.order:make_order_replacement_card", F(), "request_order_card", ends_turn=True),
    # as order_replacement_card, per transaction: the call's own txn handle, the caller's yes recorded, then open_dispute runs once
    Impl("open_dispute", "bank_action", "Open a dispute on a transaction",
         F({"request_dispute", "confirm_dispute", "open_dispute"}),
         ("bank.request_dispute", "bank.confirm_dispute", "bank.open_dispute"), T("request_dispute"), 2, F({"list_transactions"}),
         "readback", ("verify_via_keypad", "go_by_tool_result"), F({"confirmation", "output_mask", "policy_ownership"}),
         "synapse.workers.tools.dispute:make_open_dispute", F(), "request_dispute"),
    # no call action marks these state-changing; call-state tiers their routes by action (MIN_TIER) at call time
    Impl("verify_caller", "session", "Verify the caller by voice, or voice and date of birth", F(),
         ("call.voice_verify", "call.dob_verify"), "unverified", 3, F(), None, ("keypad_entry",),
         F({"voice_auth", "dob_diverted", "policy_tier"}), "synapse.workers.tools.verify:make_verify_caller", F(), None),
    Impl("forget_me", "memory", "Delete the caller's saved data or voice profile", F(),
         ("call.forget_me", "call.forget_voiceprint", "memory.forget"), T("forget_me"), 2, F(), "readback", ("untrusted_data",),
         F({"confirmation", "policy_tier"}), "synapse.workers.tools.forget:make_forget_me", F(), None),
)
# the only actions known not to change bank state: what the lookups run. Anything else is state-changing.
READ_ONLY: frozenset[str] = F(a for i in IMPLS if i.kind == "lookup" for a in i.call_actions)


# the bank tools that reach call-state through the MCP server (MCP spec section 7); the rest set identity, ground answers,
# hold the caller's own memory or control the call, and stay in the worker
MOVED = F({"list_cards", "check_balance", "list_transactions", "request_freeze", "order_replacement_card", "open_dispute"})
RELAYED: frozenset[str] = F(a for i in IMPLS if i.id in MOVED for a in i.call_actions)


def state_changing(action: str) -> bool:
    return action not in READ_ONLY


# built-in tools with no studio Impl yet: no studio agent can grant one
PLANNED: frozenset[str] = F()
ALL_TOOL_NAMES: frozenset[str] = F(i.id for i in IMPLS)


def get(impl_id: str) -> Impl | None:
    return next((i for i in IMPLS if i.id == impl_id), None)


def check_complete(impls: Sequence[Impl] = IMPLS) -> list[str]:
    """Problems, each 'id: field'. Empty when every entry is complete."""
    out = []
    for i in impls:
        bad = [
            ("id", not NAME.fullmatch(i.id)),
            ("policy_rows", not i.policy_rows and i.kind != "session"),
            ("attack_tags", not i.attack_tags),
            ("frozen_blocks", not i.frozen_blocks),
            ("factory", not _FACTORY.fullmatch(i.factory)),
            ("min_tier", i.min_tier not in tiers.TIERS),
            ("max_calls", not 1 <= i.max_calls <= 20),
            ("entry_action", i.entry_action is not None and i.entry_action not in i.call_actions),
            ("params", not i.params <= {"tags"}),
            ("confirm", i.state_changing and not i.confirm),
            ("companions", i.state_changing and not any(c.kind == "lookup" for c in map(get, i.companions) if c)),
        ]
        out += [f"{i.id}: {name}" for name, wrong in bad if wrong]
    return out


def catalogue_sha(impls: Iterable[Impl], blocks: Mapping[str, str] = FROZEN_LIBRARY) -> str:
    """The impls' fields and every frozen block's id and text: a text edit makes every gate and bundle stale."""
    rows = [{f.name: sorted(v) if isinstance(v := getattr(i, f.name), frozenset) else v
             for f in fields(i) if f.name not in ("factory", "ends_turn")} for i in sorted(impls, key=lambda i: i.id)]
    return hashlib.sha256(canonical_json({"impls": rows, "frozen": dict(blocks)})).hexdigest()


CATALOGUE_SHA = catalogue_sha(IMPLS)
if missing := check_complete(IMPLS):
    raise RuntimeError(f"catalogue incomplete: {missing}")
register_tool_names(ALL_TOOL_NAMES)
