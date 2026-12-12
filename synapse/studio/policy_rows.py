"""The studio permission rows (P50 to P62), added to the production table without touching it.

`RULES` and `ACTIONS` here are the production rows plus these. Pass them to `authorize(..., rules=RULES, actions=ACTIONS)`
or use `decide`."""

from synapse.policy import rules as production
from synapse.policy.engine import authorize, check_rules, policy_sha256 as _sha
from synapse.policy.model import ActionSpec, Context, Decision, Resource, Rule, Subject
from synapse.studio import conditions as _conditions  # noqa: F401  (registers the conditions the rows name)
from synapse.studio.conditions import REASON_CODES  # noqa: F401

F = frozenset
STAFF, INTERNAL = F({"staff-gateway"}), F({"internal"})
A, D, S, U = "admin", "studio_designer", "supervisor", "auditor"
READERS = F({A, D, S, U, "superuser", "operator", "engineer"})


def _staff(id_: str, actions: set[str], roles: set[str], *conditions: str) -> Rule:
    return Rule(id_, F(actions), listeners=INTERNAL, identities=STAFF, roles=F(roles), conditions=conditions)


STUDIO_RULES: tuple[Rule, ...] = (
    Rule("P50", F({"studio.read"}), listeners=INTERNAL, identities=STAFF, roles=READERS),
    Rule("P61A", F({"studio.read", "studio.assistant_use"}), listeners=INTERNAL, identities=F({"studio-assistant"}),
         conditions=("session_owner",)),
    _staff("P51", {"studio.draft"}, {A, D}, "not_builtin", "draft_owner_or_admin"),
    _staff("P52", {"studio.submit"}, {A, D}, "draft_owner_or_admin"),
    Rule("P53", F({"studio.gate_report"}), listeners=INTERNAL, identities=F({"studio-runner"})),
    _staff("P54", {"studio.approve"}, {A}, "stepup_fresh"),
    _staff("P55", {"studio.red_team_waive"}, {A}, "stepup_fresh"),  # accept a judged red team breach: the reason is audited
    _staff("P55R", {"studio.red_team_run"}, {A, D}),  # run the live version's red team tests again (spends model tokens)
    _staff("P54R", {"studio.reject"}, {A, D, S}, "stepup_fresh", "reason_code_valid"),  # the designer or a supervisor discards a candidate
    _staff("P56", {"studio.activate"}, {A, D}, "stepup_fresh"),
    _staff("P56S", {"studio.impact_seen"}, {A, D}),  # record that the impact of one agent version was seen; promotion needs it
    _staff("P57", {"studio.retire"}, {A}, "stepup_fresh", "reason_code_valid"),
    _staff("P57R", {"studio.rollback"}, {A, D}, "stepup_fresh"),
    _staff("P58", {"studio.disable"}, {A, S}, "stepup_fresh", "reason_code_valid"),
    _staff("P59", {"studio.kill_switch"}, {A}, "stepup_fresh", "reason_code_valid"),
    Rule("P59W", F({"studio.kill_switch"}), listeners=INTERNAL, identities=F({"studio-watch"}),
         conditions=("kill_on_only", "reason_code_valid")),  # the watcher turns kill ON; it has no step-up and no off
    _staff("P60", {"studio.bind"}, {A, D}, "draft_owner_or_admin"),
    _staff("P61", {"studio.assistant_use"}, {A, D}, "session_owner"),
    _staff("P63", {"studio.propose"}, {A, D}),  # queue call findings for the improvement loop; its candidate still needs a person
    Rule("P64W", F({"studio.job_work"}), listeners=INTERNAL, identities=F({"studio-assistant"})),
    _staff("P62", {"studio.audit_read"}, {A, U}),
)
_CHANGING = {"studio.draft", "studio.submit", "studio.gate_report", "studio.approve", "studio.reject",
             "studio.activate", "studio.impact_seen", "studio.rollback", "studio.retire", "studio.disable", "studio.kill_switch", "studio.bind", "studio.job_work", "studio.propose",
             "studio.red_team_waive", "studio.red_team_run"}
STUDIO_ACTIONS: dict[str, ActionSpec] = {
    a: ActionSpec(state_changing=a in _CHANGING) for a in sorted({a for r in STUDIO_RULES for a in r.actions})}

RULES: tuple[Rule, ...] = production.RULES + STUDIO_RULES
ACTIONS: dict[str, ActionSpec] = {**production.ACTIONS, **STUDIO_ACTIONS}
check_rules(RULES, ACTIONS)


def policy_sha256() -> str:
    """The studio table's hash: the production code bytes plus the studio conditions. The studio Decider carries it, so one
    hash means the same thing in every row. Stored hashes of studio rows change once, when this lands (they were table-only)."""
    from pathlib import Path
    return _sha(RULES, ACTIONS, production.code_bytes() + (Path(__file__).parent / "conditions.py").read_bytes())


def decide(subject: Subject, action: str, resource: Resource, ctx: Context) -> Decision:
    return authorize(subject, action, resource, ctx, rules=RULES, actions=ACTIONS)
