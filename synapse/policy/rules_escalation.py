"""The escalation rows P40 to P4C, one per route action, and the system rule for tick moves."""
from synapse.pki.spec import AGENTS

from .model import Rule

F = frozenset
INTERNAL, AGENT, CAP, STAFF_GW, STAFF = F({"internal"}), AGENTS, F({"capability"}), F({"staff-gateway"}), F({"staff"})
AGENT_ROLE, SUPERVISOR, ADMIN = F({"agent"}), F({"supervisor"}), F({"admin"})


def _worker(id_: str, action: str, *conditions: str) -> Rule:
    return Rule(id_, F({action}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call", *conditions))


def _staff(id_: str, action: str, roles: frozenset = F(), *conditions: str) -> Rule:
    return Rule(id_, F({action}), listeners=INTERNAL, identities=STAFF_GW, audiences=STAFF, roles=roles, conditions=conditions)


RULES: tuple[Rule, ...] = (
    _worker("P40", "escalation.raise", "call_open"),
    _worker("P41", "escalation.cancel", "escalation_waiting"),
    _worker("P42", "escalation.read"),
    _worker("P4E", "escalation.media"),
    _staff("P43", "presence.set", AGENT_ROLE, "presence_move_valid"),
    _staff("P44", "presence.heartbeat", AGENT_ROLE),
    _staff("P45", "presence.offline"),
    _staff("P46", "queue.read", AGENT_ROLE | SUPERVISOR),
    _staff("P47", "escalation.accept", AGENT_ROLE, "offered_to_user"),
    _staff("P48", "escalation.decline", AGENT_ROLE, "offered_to_user"),
    _staff("P49", "call.flag", SUPERVISOR, "same_team"),
    _staff("P4A", "call.facts", AGENT_ROLE | SUPERVISOR, "assigned_or_team"),
    _staff("P4B", "routing.read", ADMIN),
    _staff("P4C", "routing.edit", ADMIN),
    # the staff routes as call-state serves them: the console's identity (X-Staff-Token is checked by call-state), decided by the guard.
    # P43-P48 name the staff-gateway identity with a role, which no certificate or session carries in this tree
    Rule("P4D", F({"staff.presence_set", "staff.heartbeat", "staff.leaving", "staff.wrapup", "staff.offers_read", "staff.escalation_accept",
                   "staff.escalation_decline", "staff.escalation_say", "staff.escalation_hand_back", "staff.escalation_end_call", "staff.escalation_mine", "staff.escalations_handled", "staff.monitor_read", "staff.monitor_start", "staff.monitor_renew", "staff.monitor_stop", "staff.take_over", "staff.call_end", "staff.escalation_aside",
                   "staff.routing_mode_read", "staff.routing_mode_set", "staff.routing_read", "staff.routing_save", "staff.transfer_targets", "staff.escalation_transfer"}),
         listeners=INTERNAL, identities=F({"console"})),
    # documents the actor of a tick move (the engine's audit callable); never decided for a request
    Rule("P-ESC-SYS", F({"escalation.move"}), listeners=INTERNAL, identities=F({"callstate"})),
)
