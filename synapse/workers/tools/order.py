"""Order a replacement card, read back and confirmed like a freeze."""
import logging

from livekit.agents import RunContext, StopResponse, function_tool
from livekit.agents.llm import ToolResult

from synapse.workers import lines
from synapse.workers.ability import Made
from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import answer
from synapse.workers.confirm import ConfirmedAction
from synapse.workers.flow_engine import confirm_over_without_engine
from synapse.workers.tools.account import bank_down, refusal
from synapse.workers.tools.freeze import MAX_CORRECTIONS, _ordered, _release_confirm, corrected, held_by_person, held_for_review, not_confirmed, turn_state

log = logging.getLogger(__name__)


@function_tool
@timed_tool
async def order_replacement_card(host, context: RunContext[CallDeps], card: str) -> str | ToolResult:
    """Ask to order a replacement for a card. The system reads it back to the caller, waits for their yes and orders it itself.

    Args:
        card: the card handle from list_cards, for example card-1
    """
    if not host._claim_turn("action"):
        raise StopResponse()
    if ("order", card) in host._asked:
        raise StopResponse()
    host._asked.add(("order", card))
    async with context.userdata.freeze_lock:  # one confirmation at a time per call: call-state holds one pending record
        if host._dropped:
            if not host._told:
                host._told = True
                context.session.say(context.userdata.lines.ORDER_OTHER_DROPPED)
            raise StopResponse()
        return await _order(host, context, card)


async def _order(host, context, card: str) -> str | ToolResult:
    """As _freeze: call-state records the ask, the caller's yes is recorded by code, then call-state runs the order once."""
    client, engine = context.userdata.client, context.userdata.engine
    fl = {} if engine is None else {"flow": True}

    async def seen(call):
        r = await call
        if engine is not None and isinstance(r, dict) and r.get("flow"):
            await engine.observed(r["flow"])
        return r
    try:
        async with host.checking(context):
            r = await seen(client.request_order_card(card, **fl))
    except Exception as e:
        await _release_confirm(client, engine)
        bank_down(context, e)
    if r.get("refused") == "already ordered":
        context.session.say(context.userdata.lines.ORDER_ALREADY)
        raise StopResponse()
    if held_by_person(r):
        raise StopResponse()
    if "refused" in r:
        return refusal(host, r)
    if (picked := await held_for_review(context, r, card, r["kind"], r["last4"])) is None:
        raise StopResponse()
    card, kind, last4 = picked
    over: str | None = "failed"  # what call-state is told if the confirmation ends without an order (None: it ran)
    try:
        try:
            text = lines.order_readback(kind, last4)
            playing = None if engine is None else engine.entered_after(text)
            async def order():
                try:
                    return await seen(client.order_card(card, **fl))
                except Exception as e:
                    log.warning("call %s: order request failed: %s", context.userdata.call_id, type(e).__name__)
                    return {"late": await _ordered(client, card)}
            for _ in range(MAX_CORRECTIONS + 1):
                outcome = await ConfirmedAction(lines.order_readback(kind, last4), lambda: seen(client.confirm_order_card(card, **fl)), order,
                                                decide=lambda t: answer(t, kind, last4), ask_again=lines.action_ask_again(),
                                                on_playing=playing)
                if (outcome.result or {}).get("refused") != "detail corrected" or (fixed := await corrected(client, context.userdata.call_id)) is None:
                    break
                card, kind, last4 = fixed
                context.session.say(lines.detail_corrected())
        except Exception as e:
            log.warning("call %s: order confirmation failed: %s", context.userdata.call_id, type(e).__name__)
            context.session.say(lines.action_failed())
            raise StopResponse()
        if outcome.result is None:
            host._dropped = not outcome.decided
            over = "no" if outcome.decided else "unclear"
            if getattr(context.userdata, "mode", "active") == "passive":
                raise StopResponse()
            ended, over = over, None
            await not_confirmed(context, ended, lines.action_not_confirmed())
            raise StopResponse()
        if held_by_person(outcome.result):
            raise StopResponse()
        late =outcome.result.get("late", "ran")
        if late is None:
            context.session.say(lines.order_unknown())
            raise StopResponse()
        if "refused" in outcome.result or late is False:
            context.session.say(lines.action_failed())
            raise StopResponse()
        over = None
        context.session.say(lines.order_done(kind, last4))
        return ToolResult(f"The replacement for the {kind} card ending {last4} was ordered and the system has already "
                          "told the caller. Do not repeat it.", reply_required=False)
    finally:
        if over is not None:
            if engine is not None:
                await engine.confirm_over(over)
            else:
                await confirm_over_without_engine(client, over)


def make_order_replacement_card(host) -> Made:
    return Made(order_replacement_card.__get__(host, type(host)), turn_state(host))
