"""The production rule table, as data."""
from functools import lru_cache
from pathlib import Path

from synapse.pki.spec import AGENTS
from synapse.studio.catalogue import IMPLS

from . import conditions as _conditions, conditions_escalation as _conditions_escalation  # noqa: F401  (register the conditions the rows name)
from .engine import check_rules, policy_sha256 as _sha
from .model import ActionSpec, Rule
from .rules_escalation import RULES as ESCALATION_RULES

F = frozenset
BANK = {"bank." + a for i in IMPLS if i.kind in ("lookup", "bank_action") for a in i.call_actions}
CONFIRM, FREEZE = "bank.confirm_freeze", "bank.freeze_card"
CONFIRMS = F({CONFIRM, "bank.confirm_order_card", "bank.confirm_dispute"})
RUNS = F({FREEZE, "bank.order_card", "bank.open_dispute"})  # one pending record, asked then confirmed
INTERNAL, PUBLIC = F({"internal"}), F({"public"})
AGENT, CAP = AGENTS, F({"capability"})
BANK_IDS = AGENTS | {"mcp"}  # the MCP server relays a bank action with the worker's token; the agent claim is still checked
SUBJECT_READERS = F({"memory", "knowledge"})
P6_CONDITIONS = ("bound_to_call", "call_verified", "guard_unlocked", "action_allowed", "card_known", "card_owned", "txn_known")
VERIFIED_CALLER = ("bound_to_call", "caller_verified")
STRONG_CALLER = ("bound_to_call", "caller_strong", "guard_unlocked")  # recall returns earlier calls: a voice match alone is not enough
KNOWLEDGE_ACTIONS = F({"knowledge.search"})

RULES: tuple[Rule, ...] = (
    Rule("P0a", F({"page.read"}), listeners=PUBLIC),
    Rule("P0b", F({"health.read"}), listeners=INTERNAL, identities=F({"*"})),
    Rule("P0c", F({"test.reset_bank"}), listeners=INTERNAL, identities=F({"e2e"})),  # the e2e helper only; the route exists only in the test posture
    Rule("P1", F({"call.create"}), listeners=PUBLIC, identities=F({"browser"}), conditions=("origin_allowed", "admitted")),
    Rule("P2", F({"call.verify"}), listeners=PUBLIC, identities=F({"browser"}), audiences=F({"caller"}),
         conditions=("bound_to_call", "call_open", "no_other_customer", "account_unlocked")),
    Rule("P3", F({"call.end"}), listeners=PUBLIC, identities=F({"browser"}), audiences=F({"caller"}), conditions=("bound_to_call",)),
    Rule("P3v", F({"call.voice_leg"}), listeners=PUBLIC, identities=F({"browser"}), audiences=F({"caller"}),
         conditions=("bound_to_call", "call_open")),  # a chat caller adds a voice leg; the route refuses a call that is not chat
    # a voice caller's fresh room token for a rejoin; no call_open: the route answers an ended, chat-only or unknown call alike
    Rule("P3r", F({"call.token_refresh"}), listeners=PUBLIC, identities=F({"browser"}), audiences=F({"caller"}), conditions=("bound_to_call",)),
    # a chat caller sends a message; the route refuses an ended or non-chat call itself, with the chat's fixed lines
    Rule("P3c", F({"call.chat_send"}), listeners=PUBLIC, identities=F({"browser"}), audiences=F({"caller"}), conditions=("bound_to_call",)),
    Rule("P3s", F({"call.chat_stream"}), listeners=PUBLIC, identities=F({"browser"}), audiences=F({"caller"}),
         conditions=("bound_to_call",)),  # the chat caller reads its own call's stream; no call_open: an ended call replays, then closes
    Rule("P3u", F({"call.voice_forget"}), listeners=PUBLIC, identities=F({"browser"}), audiences=F({"caller"}),
         conditions=("bound_to_call", "call_open")),  # the caller page's own-voice erase; the route checks the tier
    # the caller page's chat verification and demo phone: the same logic as the worker's routes, on the call's own keypad token only
    Rule("P3x", F({"call.caller_verify_start", "call.caller_verify_code", "call.demo_phone"}), listeners=PUBLIC, identities=F({"browser"}),
         audiences=F({"caller"}), conditions=("bound_to_call", "call_open")),
    Rule("P3a", F({"call.end", "call.closed"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call",)),
    # the caller page's reads and writes on its own call: an export and a feedback also work after the end (the route checks the rest)
    Rule("P3t", F({"call.transcript_export", "call.feedback", "call.caller_verification"}), listeners=PUBLIC, identities=F({"browser"}), audiences=F({"caller"}),
         conditions=("bound_to_call",)),
    Rule("P3w", F({"call.chat_leg"}), listeners=PUBLIC, identities=F({"browser"}), audiences=F({"caller"}),
         conditions=("bound_to_call", "call_open")),
    Rule("P4", F({"call.read_state", "call.read_record"}), listeners=INTERNAL, identities=AGENT, audiences=CAP,
         conditions=("bound_to_call",)),
    Rule("P4L", F({"call.read_state"}), listeners=INTERNAL, identities=SUBJECT_READERS, audiences=CAP,
         conditions=("bound_to_call",), legacy=True),
    Rule("P4s", F({"call.read_subject"}), listeners=INTERNAL, identities=SUBJECT_READERS, audiences=SUBJECT_READERS,
         conditions=("bound_to_call", "audience_matches_identity")),
    Rule("P5", F({"call.handoff"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call", "handoff_ok")),
    Rule("P5b", F({"call.joined"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call", "joined_ok")),
    Rule("P5c", F({"call.caller_joined"}), listeners=INTERNAL, identities=AGENT, audiences=CAP,
         conditions=("bound_to_call", "call_open")),
    Rule("P6", F(BANK - CONFIRMS - RUNS), listeners=INTERNAL, identities=BANK_IDS, audiences=CAP,
         conditions=P6_CONDITIONS),
    Rule("P7", F(BANK & CONFIRMS), listeners=INTERNAL, identities=BANK_IDS, audiences=CAP, conditions=P6_CONDITIONS + ("pending_for_card",)),
    Rule("P7a", F(BANK & RUNS), listeners=INTERNAL, identities=BANK_IDS, audiences=CAP, conditions=P6_CONDITIONS + ("confirmed_in_window",)),
    Rule("P8", F({"memory.save"}), listeners=INTERNAL, identities=AGENT, audiences=F({"memory"}), conditions=VERIFIED_CALLER),
    Rule("P8L", F({"memory.save"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=VERIFIED_CALLER, legacy=True),
    Rule("P8R", F({"memory.recall"}), listeners=INTERNAL, identities=AGENT, audiences=F({"memory"}), conditions=STRONG_CALLER),
    Rule("P8RL", F({"memory.recall"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=STRONG_CALLER, legacy=True),
    # a registered connector tool: the owner file's tier (default strong_verified) must be met; the per-call cap is the route's
    Rule("P8T", F({"tool.connector_call"}), listeners=INTERNAL, identities=AGENT, audiences=CAP,
         conditions=("bound_to_call", "call_open", "connector_tier", "guard_unlocked")),
    # the MCP server asks before every http tool call; pin, step, tier, cap and customer are the route's own checks
    Rule("P8M", F({"tool.check"}), listeners=INTERNAL, identities=F({"mcp"}), conditions=("call_open", "guard_unlocked")),
    # an http write asked for, then the caller's yes recorded by worker code; the tool's own checks are the route's
    Rule("P8W", F({"tool.write", "tool.confirm"}), listeners=INTERNAL, identities=AGENT, audiences=CAP,
         conditions=("bound_to_call", "call_open", "guard_unlocked")),
    # the MCP server's record of a tool call it ran: no end or lock condition, so an outcome is never lost to a later change
    Rule("P8ME", F({"tool.event"}), listeners=INTERNAL, identities=F({"mcp"})),
    # its fetch's report for the breaker: no tier, end or lock condition, so a report is never lost to a later change of the call
    Rule("P8TR", F({"tool.connector_result"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call",)),
    Rule("P9", F({"memory.forget"}), listeners=INTERNAL, identities=AGENT, audiences=F({"memory"}), conditions=VERIFIED_CALLER),
    Rule("P9L", F({"memory.forget"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=VERIFIED_CALLER, legacy=True),
    Rule("P10", KNOWLEDGE_ACTIONS, listeners=INTERNAL, identities=AGENT, audiences=F({"knowledge"}),
         conditions=("bound_to_call", "call_open")),
    Rule("P10L", KNOWLEDGE_ACTIONS, listeners=INTERNAL, identities=AGENT, audiences=CAP,
         conditions=("bound_to_call", "call_open"), legacy=True),
    # voice login: the worker's routes (the route refuses an ended call or too low a tier itself)
    # each also needs the active agent's pin to grant the tool that calls it. reset_verification only lowers the tier: any agent
    Rule("P5v", F({"call.voice_verify", "call.dob_verify", "call.chat_verify_start", "call.chat_verify_code"}),
         listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call", "grants_verify")),
    Rule("P5n", F({"call.voice_enrol"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call", "grants_enrol")),
    Rule("P5d", F({"call.forget_voiceprint", "call.forget_me", "call.forget_confirm"}),
         listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call", "grants_forget")),
    Rule("P5y", F({"call.reset_verification"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call",)),
    # flow reads: a read that may write one system flow row (lazy expiry moves a position the clock owes), as /record does
    Rule("P4f", F({"call.flow_read", "call.flow_graph_read", "call.chat_read", "call.review_read"}), listeners=INTERNAL, identities=AGENT, audiences=CAP,
         conditions=("bound_to_call",)),
    # the worker's writes of the position, one audit row (hold) or the transcript; the route refuses an ended call itself.
    # transcript_live: a partial or a speaking edge, an event row only (nothing on the call): decided, no allow row
    Rule("P5f", F({"call.flow_event", "call.flow_turn", "call.flow_entered", "call.flow_spoken", "call.flow_hold",
                   "call.transcript_write", "call.transcript_live", "call.summary_write", "call.rating_write", "call.recall_write", "call.chat_ack", "call.chat_expect", "call.review_cancel"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call",)),
    # the worker reports a flagged caller turn: the call locks (call-state keeps it; nothing releases it before the end)
    Rule("P5g", F({"call.guard_flag"}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call", "call_open")),
    # staff routes: the console's identity only (X-Staff-Token is checked by call-state, outside the library); no call binding.
    # The call reads may write one system flow row (lazy expiry), flows_reload writes one flow_store/reloaded row and changes no call
    Rule("P30", F({"staff.calls_list", "staff.call_read", "staff.events_read", "staff.flows_adopted", "staff.flows_reload",
                   "staff.demo_simulator", "staff.call_actions_read", "staff.customer_locks", "staff.refusals_read",
                   "staff.prompt_usage_read", "staff.customer_ref", "staff.call_explain_read", "staff.health_calls_read",
                   "staff.breakers_read", "staff.review_scores"}),  # review_scores: closed yes/partly/no answers to Langfuse, no state; demo_simulator: the demo seed's caller list, route present only with SYNAPSE_DEMO_SEED=1

         listeners=INTERNAL, identities=F({"console"})),
    Rule("P31", F({"staff.call_state_read", "staff.voice_status", "staff.voice_summary"}), listeners=INTERNAL, identities=F({"console", "e2e"})),
    Rule("P32", F({"staff.bank_counts"}), listeners=INTERNAL, identities=F({"e2e"})),  # the bank seed check: counts only, no PII
    Rule("P33", F({"staff.customer_forget"}), listeners=INTERNAL, identities=F({"retention", "console"})),  # full forget: retention, and the console (its superuser-only /admin/privacy page); no call binding
    Rule("P34", F({"staff.dob_unlock", "staff.pin_unlock"}), listeners=INTERNAL, identities=F({"retention", "console"})),  # lifts a date-of-birth or keypad lock; audited. console: the supervisor's lock page
    Rule("P35", F({"staff.simulator_phone"}), listeners=INTERNAL, identities=F({"console"})),  # demo only: the console's phone panel reads the pending code; the route exists only with SYNAPSE_SIMULATOR=1
    # the observer service: the event feed, its signal, intervention proposal, verdict and coverage writes, and the post-call
    # review (an ended call's masked transcript and closed decision rows in, the review out); nothing else (any other action falls to P29)
    Rule("P36", F({"staff.events_read", "staff.signal_write", "staff.intervention_write", "staff.verdict_write", "staff.coverage_write",
                   "staff.review_input_read", "staff.post_call_review_write"}), listeners=INTERNAL,
         identities=F({"observer"})),
    # the supervisor's coach code and the desk's staff reviews; the role is the route's own check (X-Staff-Role, from the console)
    Rule("P39", F({"staff.coach", "staff.approvals_read", "staff.approval_claim", "staff.approval_decide", "staff.correction_read", "staff.field_fix"}), listeners=INTERNAL,
         identities=F({"console"})),
    Rule("P37", F({"knowledge.answers_read"}), listeners=INTERNAL, identities=F({"console"})),  # the answers page reads the log: read-only, no call binding
    Rule("P38", F({"knowledge.documents_read", "knowledge.documents_write", "knowledge.answers_review"}), listeners=INTERNAL, identities=F({"console"})),  # console writes behind the write bearer: drafts, approve, answer review; the service adds its own bearer
    Rule("P28", F({"staff.manage"}), effect="deny"),
) + ESCALATION_RULES

_SAVES = {"call.create", "call.verify", "call.end", "call.closed", "call.handoff", "call.joined", "call.caller_joined",
          "memory.save", "memory.forget", "tool.connector_call", "tool.check", "tool.write", "tool.confirm", "tool.event",
          "escalation.raise", "escalation.cancel", "escalation.media", "presence.set", "presence.offline", "escalation.accept",
          "escalation.decline", "call.flag", "call.guard_flag", "routing.edit", "escalation.move",
          "call.flow_event", "call.flow_turn", "call.flow_entered", "call.flow_spoken", "call.flow_hold", "call.transcript_write", "call.summary_write", "call.rating_write", "call.recall_write", "call.chat_ack", "call.chat_expect", "call.voice_leg", "call.chat_send", "call.voice_forget", "call.caller_verify_start", "call.caller_verify_code",
          "call.voice_verify", "call.dob_verify", "call.reset_verification", "call.forget_voiceprint",
          "call.chat_leg", "call.feedback", "call.token_refresh",
          "call.forget_me", "call.forget_confirm", "call.chat_verify_start", "call.chat_verify_code", "call.voice_enrol", "staff.customer_forget", "staff.dob_unlock", "staff.pin_unlock",
          "staff.flows_reload", "staff.signal_write", "staff.intervention_write", "staff.verdict_write", "staff.coach", "staff.approval_claim",
          "staff.approval_decide", "staff.field_fix", "call.review_cancel", "staff.presence_set", "staff.wrapup", "staff.escalation_accept", "staff.escalation_decline",
          "staff.escalation_say", "staff.escalation_hand_back", "staff.escalation_end_call", "staff.escalation_mine", "staff.routing_mode_set", "staff.routing_save", "staff.monitor_start", "staff.monitor_stop", "staff.escalation_transfer", "staff.take_over", "staff.call_end"}
ACTIONS: dict[str, ActionSpec] = {
    a: ActionSpec(state_changing=a in _SAVES or (a.startswith("bank.") and a not in ("bank.list_cards", "bank.get_balance", "bank.list_transactions")),
                  audit_allow=a not in ("health.read", "page.read", "presence.heartbeat", "call.transcript_live", "call.caller_verification", "staff.heartbeat", "staff.leaving", "staff.monitor_read", "staff.escalation_aside", "staff.monitor_renew"))
    for a in sorted({a for r in RULES for a in r.actions})
}
check_rules(RULES, ACTIONS)
assert _SAVES <= set(ACTIONS), "_SAVES names an action no rule has"


@lru_cache(maxsize=1)
def code_bytes() -> bytes:
    """The bytes of the code the production rules run: every policy hash covers them."""
    here = Path(__file__).parent
    return (b"".join((here / n).read_bytes() for n in ("conditions.py", "calls.py", "conditions_escalation.py", "rules_escalation.py", "agent_view.py"))
            + (here.parent / "tiers.py").read_bytes())


@lru_cache(maxsize=1)
def policy_sha256() -> str:
    """The rule table, the action table and the bytes of the code the rules run."""
    return _sha(RULES, ACTIONS, code_bytes())
