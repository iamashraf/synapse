"""The freeze tool, and what every read-back bank action shares: review hold, correction, refusals and not-confirmed."""
import asyncio
import functools
import logging

from livekit.agents import RunContext, StopResponse, function_tool
from livekit.agents.llm import ToolResult

from synapse.workers import lines
from synapse.workers.ability import Made
from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import answer
from synapse.workers.confirm import ConfirmedAction
from synapse.workers.flow_engine import confirm_over_without_engine
from synapse.workers.review_hold import ReviewHold
from synapse.workers.tools.account import bank_down, refusal
from synapse.workers.tools.lookup import STATUS_WAIT, refresh_cards

log = logging.getLogger(__name__)


async def held_for_review(context, r: dict, card: str, kind: str, last4: str):
    """A request call-state holds for a colleague's review: hold the caller until a person decides. Returns the (card, kind,
    last4) to read back (an edit names another of the caller's cards), or None when it will not run: the fixed line is said
    here. Without a `review` in the answer nothing is held."""
    if "review" not in r:
        return card, kind, last4
    deps, engine = context.userdata, context.userdata.engine
    try:
        out = await ReviewHold(deps.client, r["review"]["id"], float(r["review"]["deadline_in"]))
    except Exception as e:  # nothing runs without call-state's approval
        log.warning("call %s: review hold failed: %s", deps.call_id, type(e).__name__)
        out = {"state": "timeout"}
    if engine is not None:
        try:
            d = await deps.client.get_flow()
            if "refused" not in d:
                await engine.observed(d)
        except Exception as e:
            log.warning("call %s: flow not read after the review: %s", deps.call_id, type(e).__name__)
    if getattr(deps, "fault", None) is not None:
        return None
    state = out.get("state")
    if state == "approved" and "card" not in out:  # a review of a dispute names a transaction, not a card: read it back as asked
        return card, kind, last4
    if state in ("approved", "edited") and out.get("card") and out.get("kind"):
        return out["card"], out["kind"], out.get("last4", last4)
    if state == "superseded":
        return None
    context.session.say({"rejected": lines.review_rejected(out.get("reason")), "cancelled": lines.review_cancelled()}.get(state, lines.review_timeout()))
    return None


MAX_CORRECTIONS = 3  # call-state's FIX_LIMIT


async def corrected(client, call_id: str):
    """The card a person corrected the pending action to, as (card, kind, last4); None when it cannot be read."""
    try:
        rid = ((await client.get_record()).get("correction") or {}).get("id")
        out = await client.review(rid) if isinstance(rid, str) else None
    except Exception as e:
        log.warning("call %s: the correction could not be read: %s", call_id, type(e).__name__)
        return None
    if isinstance(out, dict) and out.get("state") == "edited" and out.get("card") and out.get("kind"):
        return out["card"], out["kind"], out.get("last4", "****")
    return None


def held_by_person(r) -> bool:
    """call-state refused because a person holds the call: the assistant says nothing over them."""
    return isinstance(r, dict) and r.get("refused") == "person on call"


async def not_confirmed(context, over: str, line: str) -> None:
    """A confirmation ended without a yes: call-state hears it first, then the caller hears `line`, unless that move took
    the call to an escalate step, whose realiser tells the caller a person is coming."""
    client, engine = context.userdata.client, context.userdata.engine
    if engine is None:  # no flow: no escalate step to reach, so the line goes first
        context.session.say(line)
        await confirm_over_without_engine(client, over)
        return
    await engine.confirm_over(over)
    if engine.view is None or engine.view.type != "escalate":
        context.session.say(line)


async def _release_confirm(client, engine) -> None:
    """A timed-out request may still have moved call-state to its confirm step: tell it the confirmation failed."""
    if engine is not None:
        await engine.confirm_over("failed")
    else:
        await confirm_over_without_engine(client, "failed")


def _new_turn(host, _new_message=None) -> None:
    host._asked = set()  # cards a freeze (or ("order", card), ("dispute", txn)) was requested for this turn
    host._dropped = host._told = False  # this turn's later requests were dropped (and the caller told)


def turn_state(host) -> dict:
    """The state the readback tools share, and its reset. At turn_start: a turn the base hook drops resets it too."""
    _new_turn(host)
    return {"turn_start": functools.partial(_new_turn, host)}


async def _ordered(client, card: str) -> bool | None:
    """Whether the card has an order, through list_cards; None when it cannot be read in STATUS_WAIT seconds."""
    try:
        r = await asyncio.wait_for(client.list_cards(), STATUS_WAIT)
        return next(c["ordered"] for c in r["cards"] if c["card"] == card)
    except Exception as e:
        log.warning("card order status unreadable: %s", type(e).__name__)
        return None


async def _status(client, card: str) -> str | None:
    """The card's status through list_cards; None when it cannot be read in STATUS_WAIT seconds."""
    try:
        r = await asyncio.wait_for(client.list_cards(), STATUS_WAIT)
        return next(c["status"] for c in r["cards"] if c["card"] == card)
    except Exception as e:
        log.warning("card status unreadable: %s", type(e).__name__)
        return None


@function_tool
@timed_tool
async def request_freeze(host, context: RunContext[CallDeps], card: str) -> str | ToolResult:
    """Ask to freeze a card. The system reads it back to the caller, waits for their yes and does the freeze itself.

    Args:
        card: the card handle from list_cards, for example card-1
    """
    if not host._claim_turn("action"):
        raise StopResponse()
    if card in host._asked:
        raise StopResponse()
    host._asked.add(card)
    # one confirmation at a time per call: call-state has a single pending entry
    async with context.userdata.freeze_lock:
        if host._dropped:
            if not host._told:
                host._told = True
                context.session.say(context.userdata.lines.FREEZE_OTHER_DROPPED)
            raise StopResponse()
        return await _freeze(host, context, card)


async def _freeze(host, context, card: str) -> str | ToolResult:
    client, engine = context.userdata.client, context.userdata.engine
    fl = {} if engine is None else {"flow": True}

    async def seen(call):
        r = await call
        if engine is not None and isinstance(r, dict) and r.get("flow"):
            await engine.observed(r["flow"])
        return r
    try:
        async with host.checking(context):
            r = await seen(client.request_freeze(card, **fl))
    except Exception as e:
        await _release_confirm(client, engine)
        bank_down(context, e)
    if r.get("refused") == "already frozen":
        context.session.say(context.userdata.lines.FREEZE_ALREADY)
        raise StopResponse()
    if held_by_person(r):
        raise StopResponse()
    if "refused" in r:
        return refusal(host, r)
    if (picked := await held_for_review(context, r, card, r["kind"], r["last4"])) is None:
        raise StopResponse()
    card, kind, last4 = picked

    async def freeze():
        try:
            return await seen(client.freeze_card(card, **fl))
        except Exception as e:
            log.warning("call %s: freeze request failed: %s", context.userdata.call_id, type(e).__name__)
            return {"late": await _status(client, card)}
    over: str | None = "failed"  # what call-state is told if the confirmation ends without a freeze (None: it ran)
    try:
        try:
            playing = None if engine is None else engine.entered_after(context.userdata.lines.readback(kind, last4))
            for _ in range(MAX_CORRECTIONS + 1):
                outcome = await ConfirmedAction(context.userdata.lines.readback(kind, last4), lambda: seen(client.confirm_freeze(card, **fl)), freeze,
                                                decide=lambda text: answer(text, kind, last4), ask_again=context.userdata.lines.FREEZE_ASK_AGAIN,
                                                channel=context.userdata.channel, on_playing=playing)
                if (outcome.result or {}).get("refused") != "detail corrected" or (fixed := await corrected(client, context.userdata.call_id)) is None:
                    break
                card, kind, last4 = fixed
                context.session.say(lines.detail_corrected())
        except Exception as e:
            log.warning("call %s: freeze confirmation failed: %s", context.userdata.call_id, type(e).__name__)
            context.session.say(context.userdata.lines.FREEZE_FAILED)
            raise StopResponse()
        if outcome.result is None:
            host._dropped = not outcome.decided
            over = "no" if outcome.decided else "unclear"
            if getattr(context.userdata, "mode", "active") == "passive":
                raise StopResponse()
            ended, over = over, None
            await not_confirmed(context, ended, context.userdata.lines.FREEZE_NOT_CONFIRMED)
            raise StopResponse()
        if "late" in outcome.result:
            context.session.say({"frozen": context.userdata.lines.FREEZE_DONE_LATE, "active": context.userdata.lines.FREEZE_FAILED}
                                .get(outcome.result["late"], context.userdata.lines.FREEZE_UNKNOWN))
            if outcome.result["late"] == "frozen":
                await refresh_cards(host)
            else:
                host._cards = None
            raise StopResponse()
        if held_by_person(outcome.result):
            raise StopResponse()
        if "refused" in outcome.result:
            context.session.say(context.userdata.lines.FREEZE_FAILED)
            raise StopResponse()
        over = None
        context.session.say(context.userdata.lines.frozen_line(kind, last4))
        await refresh_cards(host)
        return ToolResult(f"The {kind} card ending {last4} was frozen and the system has already told the caller. "
                          "Do not repeat it.", reply_required=False)
    finally:
        # while the freeze lock is held, so the next request finds the agent step
        if over is not None:
            if engine is not None:
                await engine.confirm_over(over)
            else:
                await confirm_over_without_engine(client, over)


def make_request_freeze(host) -> Made:
    return Made(request_freeze.__get__(host, type(host)), turn_state(host))
