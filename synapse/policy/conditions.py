"""The named conditions. Each is (Subject, Resource, Context) -> a refusal reason, or None.

Handlers read their facts first (the card they looked up, the origin check, the limiter's answer) and pass them in
`Resource.attrs`; call facts come from `Context.call`.
A condition that needs call facts and finds none raises, and the engine denies with P-ERR."""
from synapse.policy.agent_view import NO_AGENTS, AgentView
from synapse.tiers import TIERS, tier_ok

from . import calls
from .engine import condition
from .model import CallFacts, Context, Resource, Subject


def _call(ctx: Context) -> CallFacts:
    if ctx.call is None:
        raise LookupError("no call facts")
    return ctx.call


def _view(c: CallFacts) -> AgentView:
    return c.agents if c.agents is not None else NO_AGENTS


def _legacy_call(c: CallFacts) -> dict:
    return {"state": c.state, "customer_id": c.customer_id, "pending_handoff": c.pending_handoff}


@condition("guard_unlocked")
def guard_unlocked(s: Subject, r: Resource, ctx: Context) -> str | None:
    """A caller turn the guard flagged locks the call until it ends: no bank action, recall or connector call."""
    return "call locked" if _call(ctx).guard_locked else None


@condition("origin_allowed")
def origin_allowed(s: Subject, r: Resource, ctx: Context) -> str | None:
    return None if r.attrs["origin_ok"] else "origin"


@condition("admitted")
def admitted(s: Subject, r: Resource, ctx: Context) -> str | None:
    return r.attrs["admit_refusal"]


@condition("bound_to_call")
def bound_to_call(s: Subject, r: Resource, ctx: Context) -> str | None:
    if s.audience is None or s.bound_call is None or r.call_id is None or s.bound_call != r.call_id:
        return "bad token"
    return None


@condition("audience_matches_identity")
def audience_matches_identity(s: Subject, r: Resource, ctx: Context) -> str | None:
    return None if s.audience is not None and s.audience == s.identity else "wrong audience"


@condition("call_open")
def call_open(s: Subject, r: Resource, ctx: Context) -> str | None:
    return "call ended" if _call(ctx).state == "ended" else None


@condition("no_other_customer")
def no_other_customer(s: Subject, r: Resource, ctx: Context) -> str | None:
    cust = _call(ctx).customer_id
    return "already verified" if cust and cust != r.attrs["customer_id"] else None


@condition("account_unlocked")
def account_unlocked(s: Subject, r: Resource, ctx: Context) -> str | None:
    return "account locked" if r.attrs["locked"] else None


@condition("call_verified")
def call_verified(s: Subject, r: Resource, ctx: Context) -> str | None:
    state = _call(ctx).state
    return None if state == "verified" else f"state is {state}"


@condition("handoff_ok")
def handoff_ok(s: Subject, r: Resource, ctx: Context) -> str | None:
    c, to = _call(ctx), r.attrs["to"]
    if c.pending_handoff == to:
        return None
    call = _legacy_call(c)
    return calls.pending_refusal(call, to) or calls.handoff_refusal(call, c.record, to, ctx.limits["hop_limit"], _view(c))


@condition("joined_ok")
def joined_ok(s: Subject, r: Resource, ctx: Context) -> str | None:
    agent = r.attrs["agent"]
    # an unknown name is never echoed into a reason; none can be pending, so it is always refused
    return calls.joined_refusal(_legacy_call(_call(ctx)), agent if agent in _view(_call(ctx)).names() else "unknown")


@condition("action_allowed")
def action_allowed(s: Subject, r: Resource, ctx: Context) -> str | None:
    c = _call(ctx)
    return calls.action_refusal(c.record, r.attrs["name"], _view(c))


def _granted(ctx: Context, *impls: str) -> str | None:
    """A worker's verify, enrol or forget route runs only for an active agent whose pin grants the tool that calls it. The
    caller's own keypad and page routes never ask this."""
    c = _call(ctx)
    view = _view(c)
    if c.record.active in view.disabled:
        return "agent disabled"
    return None if view.impls(c.record.active) & set(impls) else f"not allowed for {c.record.active}"


@condition("grants_verify")
def grants_verify(s: Subject, r: Resource, ctx: Context) -> str | None:
    return _granted(ctx, "verify_caller")


@condition("grants_enrol")
def grants_enrol(s: Subject, r: Resource, ctx: Context) -> str | None:
    return _granted(ctx, "verify_caller", "check_verification")  # both tools offer the enrolment


@condition("grants_forget")
def grants_forget(s: Subject, r: Resource, ctx: Context) -> str | None:
    return _granted(ctx, "forget_me")


DISPUTE = {"request_dispute", "confirm_dispute", "open_dispute"}  # name a transaction ("txn-N"), never a card
CARDLESS = {"list_cards", "get_balance", "list_transactions"} | DISPUTE


OFF: set[str] = set()  # registry actions refused for every caller until they have a confirmation of their own


@condition("action_available")
def action_available(s: Subject, r: Resource, ctx: Context) -> str | None:
    return "not available" if r.attrs["name"] in OFF else None


@condition("card_known")
def card_known(s: Subject, r: Resource, ctx: Context) -> str | None:
    if r.attrs["name"] in CARDLESS:
        return None
    return "unknown card" if r.attrs["card_real"] is None else None


@condition("txn_known")
def txn_known(s: Subject, r: Resource, ctx: Context) -> str | None:
    """A dispute names a transaction this call listed (its own handle map holds only the caller's own)."""
    return "unknown transaction" if r.attrs["name"] in DISPUTE and r.attrs.get("txn_real") is None else None


@condition("card_owned")
def card_owned(s: Subject, r: Resource, ctx: Context) -> str | None:
    if r.attrs["name"] in CARDLESS:
        return None
    owner = r.attrs["card_owner"]
    return None if owner is not None and owner == _call(ctx).customer_id else "card does not belong to caller"


RUN_OF = {"confirm_freeze": "freeze_card", "confirm_order_card": "order_card", "confirm_dispute": "open_dispute"}
NO_PENDING = {"freeze_card": "no pending freeze for this card", "order_card": "no pending order for this card",
              "open_dispute": "no pending dispute for this transaction"}


def _pending_for(pending, attrs, run) -> bool:
    """The call's one pending record is for this card (a dispute: this transaction) and this action."""
    key, ref = ("txn_id", attrs.get("txn_real")) if run == "open_dispute" else ("card_id", attrs["card_real"])
    return bool(pending) and pending.get(key) == ref and pending.get("action", "freeze_card") == run


@condition("pending_for_card")
def pending_for_card(s: Subject, r: Resource, ctx: Context) -> str | None:
    run = RUN_OF[r.attrs["name"]]
    return None if _pending_for(_call(ctx).pending, r.attrs, run) else NO_PENDING[run]


@condition("confirmed_in_window")
def confirmed_in_window(s: Subject, r: Resource, ctx: Context) -> str | None:
    pending = _call(ctx).pending
    ok = (_pending_for(pending, r.attrs, r.attrs["name"]) and pending["confirmed_at"] is not None
          and ctx.now - pending["confirmed_at"] <= ctx.limits["confirm_ttl"])
    return None if ok else "not confirmed"


@condition("caller_verified")
def caller_verified(s: Subject, r: Resource, ctx: Context) -> str | None:
    c = _call(ctx)
    ok_states = ("verified", "ended") if r.attrs.get("allow_ended") else ("verified",)
    return None if c.state in ok_states and c.customer_id else "caller not verified"


@condition("caller_strong")
def caller_strong(s: Subject, r: Resource, ctx: Context) -> str | None:
    c = _call(ctx)
    return None if c.state == "verified" and c.customer_id and tier_ok(c.record.tier, "memory.recall") else "caller not verified"


@condition("connector_tier")
def connector_tier(s: Subject, r: Resource, ctx: Context) -> str | None:
    """The owner's tier for the connector; an unknown or missing one is the table's (strong_verified): fail closed."""
    need = r.attrs.get("need")
    return None if tier_ok(_call(ctx).record.tier, "tool.connector_call", need if need in TIERS else None) else "tier too low"


@condition("call_not_ended")
def call_not_ended(s: Subject, r: Resource, ctx: Context) -> str | None:
    return "forbidden" if _call(ctx).state == "ended" else None
