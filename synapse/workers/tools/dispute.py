"""Open a dispute on a transaction, read back and confirmed like a freeze."""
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
from synapse.workers.tools.freeze import _release_confirm, held_by_person, held_for_review, not_confirmed, turn_state

log = logging.getLogger(__name__)


@function_tool
@timed_tool
async def open_dispute(host, context: RunContext[CallDeps], txn: str, reason: str) -> str | ToolResult:
    """Ask to open a dispute on one of the caller's transactions. The system reads it back to the caller, waits for their yes and opens it itself.

    Args:
        txn: the transaction handle from list_transactions, for example txn-2
        reason: why the caller disputes it, in a few of their own words
    """
    if not host._claim_turn("action"):
        raise StopResponse()
    if ("dispute", txn) in host._asked:
        raise StopResponse()
    host._asked.add(("dispute", txn))
    async with context.userdata.freeze_lock:  # one confirmation at a time per call: call-state holds one pending record
        if host._dropped:
            raise StopResponse()
        return await _dispute(host, context, txn, reason)


async def _dispute(host, context, txn: str, reason: str) -> str | ToolResult:
    """As _order: call-state records the ask (and holds it for a review when a rule says so), the caller's yes is recorded
    by code, then call-state opens the dispute once."""
    client, engine = context.userdata.client, context.userdata.engine
    fl = {} if engine is None else {"flow": True}

    async def seen(call):
        r = await call
        if engine is not None and isinstance(r, dict) and r.get("flow"):
            await engine.observed(r["flow"])
        return r
    try:
        async with host.checking(context):
            r = await seen(client.request_dispute(txn, reason, **fl))
    except Exception as e:
        await _release_confirm(client, engine)
        bank_down(context, e)
    if held_by_person(r):
        raise StopResponse()
    if "refused" in r:
        return refusal(host, r)
    if await held_for_review(context, r, txn, "", "") is None:
        raise StopResponse()
    over: str | None = "failed"  # what call-state is told if the confirmation ends without a dispute (None: it ran)
    try:
        try:
            text = lines.dispute_readback(r["amount"], r["description"], r["posted"])
            playing = None if engine is None else engine.entered_after(text)

            async def run():
                try:
                    return await seen(client.open_dispute(txn, **fl))
                except Exception as e:
                    log.warning("call %s: dispute request failed: %s", context.userdata.call_id, type(e).__name__)
                    return {"late": None}
            outcome = await ConfirmedAction(text, lambda: seen(client.confirm_dispute(txn, **fl)), run,
                                            decide=lambda t: answer(t, "", ""), ask_again=lines.action_ask_again(),
                                            on_playing=playing)
        except Exception as e:
            log.warning("call %s: dispute confirmation failed: %s", context.userdata.call_id, type(e).__name__)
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
        if outcome.result.get("late", "ran") is None:
            context.session.say(lines.dispute_unknown())
            raise StopResponse()
        if "refused" in outcome.result:
            context.session.say(lines.action_failed())
            raise StopResponse()
        over = None
        context.session.say(lines.dispute_done())
        return ToolResult("The dispute was opened and the system has already told the caller. Do not repeat it.",
                          reply_required=False)
    finally:
        if over is not None:
            if engine is not None:
                await engine.confirm_over(over)
            else:
                await confirm_over_without_engine(client, over)


def make_open_dispute(host) -> Made:
    return Made(open_dispute.__get__(host, type(host)), turn_state(host))
