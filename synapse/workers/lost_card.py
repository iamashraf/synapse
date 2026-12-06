"""The lost-card agent: bank tools are calls to the call-state service; memory recall goes to the memory service."""
import asyncio
import logging

import httpx
from livekit.agents import RunContext, StopResponse, function_tool, llm
from livekit.agents.llm import ToolResult

from synapse.workers import lines
from synapse.workers.account_tools import AccountTools, bank_down
from synapse.workers.base import CallDeps, SynapseAgent, timed_tool
from synapse.workers.common import answer, format_memory, safe_tool_result
from synapse.workers.confirm import ConfirmedAction
from synapse.workers.review_hold import ReviewHold
from synapse.workers.flow_engine import confirm_over_without_engine

# shortcut: plain HTTP on loopback; per-call worker token in dispatch metadata
log = logging.getLogger(__name__)
STATUS_WAIT = 3.0  # seconds to re-read a card's status after the freeze request timed out


async def held_for_review(context, r: dict, card: str, kind: str, last4: str):
    """A request call-state holds for a colleague's review: hold the caller until a person decides. -> the (card, kind, last4)
    to read back (an edit names another of the caller's cards), or None when it will not run: the fixed line is said here.
    Without a `review` in the answer nothing is held and the request goes on as before."""
    if "review" not in r:
        return card, kind, last4
    deps, engine = context.userdata, context.userdata.engine
    try:
        out = await ReviewHold(deps.client, r["review"]["id"], float(r["review"]["deadline_in"]))
    except Exception as e:  # the hold task failed: nothing runs without call-state's approval, so say the safe line
        log.warning("call %s: review hold failed: %s", deps.call_id, type(e).__name__)
        out = {"state": "timeout"}
    if engine is not None:  # a decision moved the position in call-state (review step -> confirm step): read it again
        try:
            d = await deps.client.get_flow()
            if "refused" not in d:
                await engine.observed(d)
        except Exception as e:
            log.warning("call %s: flow not read after the review: %s", deps.call_id, type(e).__name__)
    if getattr(deps, "fault", None) is not None:  # a fault handed the call to a person meanwhile: nothing runs, nothing is said
        return None
    state = out.get("state")
    if state in ("approved", "edited") and out.get("card") and out.get("kind"):
        return out["card"], out["kind"], out.get("last4", last4)
    if state == "superseded":  # a person took the call, or the call moved on: nothing runs, and the assistant says nothing over them
        return None
    context.session.say({"rejected": lines.review_rejected(), "cancelled": lines.review_cancelled()}.get(state, lines.review_timeout()))
    return None


MAX_CORRECTIONS = 3  # call-state's FIX_LIMIT: each correction is read back to the caller once more


async def corrected(client, call_id: str):
    """The card a person corrected the pending action to, as (card, kind, last4); None when it cannot be read (the confirmation
    then ends with nothing done). Read through the call record's correction id and the review route the hold uses."""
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


async def _release_confirm(client, engine) -> None:
    """A timed-out request may still have moved call-state to its confirm step: tell it the confirmation failed (only
    while it shows that step; confirm_over* swallow their own errors)."""
    if engine is not None:
        await engine.confirm_over("failed")
    else:
        await confirm_over_without_engine(client, "failed")


class LostCard(AccountTools, SynapseAgent):
    label = "lost_card"

    def __init__(self, **kw):
        super().__init__(**kw)
        self._asked: set[str | tuple[str, str]] = set()  # cards a freeze (or ("order", card)) was requested for this turn: confirmed once
        self._dropped = self._told = False  # this turn's later requests were dropped (and the caller told)
        self._cards: str | None = None  # the cards text for the instructions; None until fetched for this verification

    async def _facts(self, tier: str) -> str:
        """The caller's cards, once per verification (the fetch is an audited list_cards). A failed fetch leaves the
        text empty and is not retried: the verification fact is still told and the model can call list_cards."""
        if tier == "unverified":
            self._cards = None
            return ""
        if self._cards is None:
            self._cards = ""
            try:
                r = await asyncio.wait_for(self.session.userdata.client.list_cards(), STATUS_WAIT)
                self._cards = "" if "refused" in r else lines.cards_note(r["cards"])
            except Exception as e:  # the type only
                log.warning("call %s: could not fetch the cards: %s", self.session.userdata.call_id, type(e).__name__)
        return self._cards

    async def _refresh_cards(self) -> None:
        """After a freeze: the cards text again, so it shows the new status. Best effort: the freeze is done."""
        self._cards = None
        try:
            await self._tell_verification(llm.ChatContext.empty())
        except Exception as e:
            log.warning("call %s: could not refresh the cards: %s", self.session.userdata.call_id, type(e).__name__)

    async def on_user_turn_completed(self, turn_ctx, new_message):
        self._asked, self._dropped, self._told = set(), False, False
        await super().on_user_turn_completed(turn_ctx, new_message)

    def _refusal(self, r):
        why = r["refused"]
        try:
            hint = self.session.userdata.lines.KEYPAD_HINT  # the channel's wording: a chat has no keypad
        except (RuntimeError, AttributeError):  # an agent that is not running (the eval fixtures and unit tests build the refusal text)
            hint = lines.KEYPAD_HINT
        return f"Refused: {why}. " + (hint if "unverified" in why else "Do not retry; explain to the caller.")

    @function_tool
    @timed_tool
    async def list_cards(self, context: RunContext[CallDeps]) -> str:
        """List the caller's cards."""
        try:
            async with self.checking(context):
                r = await context.userdata.client.list_cards()
        except Exception as e:
            bank_down(context, e)
        if "refused" in r:
            return self._refusal(r)
        return safe_tool_result("\n".join(f"{c['card']}: {c['kind']} card ending {c['last4']}, {c['status']}" for c in r["cards"]))

    @function_tool
    @timed_tool
    async def request_freeze(self, context: RunContext[CallDeps], card: str) -> str | ToolResult:
        """Ask to freeze a card. The system reads it back to the caller, waits for their yes and does the freeze itself.

        Args:
            card: the card handle from list_cards, for example card-1
        """
        if not self._claim_turn("action"):  # a transfer started this turn: nothing is asked or read back
            raise StopResponse()
        if card in self._asked:  # the same card twice in one turn: one confirmation
            raise StopResponse()
        self._asked.add(card)
        # one confirmation at a time per call: a second request waits here, so call-state's single pending entry is
        # never overwritten. `async with` frees the lock on every exit: an error, a timeout, an interruption, a handoff.
        async with context.userdata.freeze_lock:
            if self._dropped:  # the caller did not answer the earlier question: this one is not asked
                if not self._told:
                    self._told = True
                    context.session.say(context.userdata.lines.FREEZE_OTHER_DROPPED)
                raise StopResponse()
            return await self._freeze(context, card)

    async def _freeze(self, context, card: str) -> str | ToolResult:
        client, engine = context.userdata.client, context.userdata.engine
        fl = {} if engine is None else {"flow": True}  # the answers then carry the new position

        async def seen(call):
            r = await call
            if engine is not None and isinstance(r, dict) and r.get("flow"):
                await engine.observed(r["flow"])
            return r
        try:
            async with self.checking(context):  # the service request only: the confirmation below speaks no filler
                r = await seen(client.request_freeze(card, **fl))
        except Exception as e:
            await _release_confirm(client, engine)
            bank_down(context, e)
        if r.get("refused") == "already frozen":  # said by code, as the other freeze lines are; the model says no more
            context.session.say(context.userdata.lines.FREEZE_ALREADY)
            raise StopResponse()
        if held_by_person(r):
            raise StopResponse()
        if "refused" in r:
            return self._refusal(r)
        if (picked := await held_for_review(context, r, card, r["kind"], r["last4"])) is None:
            raise StopResponse()  # rejected, timed out or cancelled: said by code, nothing was frozen
        card, kind, last4 = picked

        async def freeze():
            try:
                return await seen(client.freeze_card(card, **fl))
            except Exception as e:  # a timeout or lost connection: the bank may have frozen it. Ask it, once.
                log.warning("call %s: freeze request failed: %s", context.userdata.call_id, type(e).__name__)
                return {"late": await self._status(client, card)}
        over: str | None = "failed"  # what call-state is told if the confirmation ends without a freeze (None: a freeze ran)
        try:
            try:  # readback refuses a kind or last 4 that is not plain data: then nothing is read and nothing is frozen
                playing = None if engine is None else engine.entered_after(context.userdata.lines.readback(kind, last4))
                for _ in range(MAX_CORRECTIONS + 1):  # a colleague corrected the card: the yes for the old one was refused, ask again
                    outcome = await ConfirmedAction(context.userdata.lines.readback(kind, last4), lambda: seen(client.confirm_freeze(card, **fl)), freeze,
                                                    decide=lambda text: answer(text, kind, last4), ask_again=context.userdata.lines.FREEZE_ASK_AGAIN,
                                                    channel=context.userdata.channel, on_playing=playing)
                    if (outcome.result or {}).get("refused") != "detail corrected" or (fixed := await corrected(client, context.userdata.call_id)) is None:
                        break
                    card, kind, last4 = fixed
                    context.session.say(lines.detail_corrected())
            except Exception as e:  # no read-back, or the task failed or was cancelled: nothing was frozen
                log.warning("call %s: freeze confirmation failed: %s", context.userdata.call_id, type(e).__name__)
                context.session.say(context.userdata.lines.FREEZE_FAILED)
                raise StopResponse()
            if outcome.result is None:  # no yes: said no, was unclear twice, stayed silent, or the read-back was cut off
                self._dropped = not outcome.decided  # no answer: the other cards waiting are not asked
                over = "no" if outcome.decided else "unclear"
                if getattr(context.userdata, "mode", "active") == "passive":  # a person took the call and the read-back was cut: they handle it
                    raise StopResponse()
                context.session.say(context.userdata.lines.FREEZE_NOT_CONFIRMED)
                raise StopResponse()
            if "late" in outcome.result:  # the request timed out after a yes: say what the bank says is true
                context.session.say({"frozen": context.userdata.lines.FREEZE_DONE_LATE, "active": context.userdata.lines.FREEZE_FAILED}
                                    .get(outcome.result["late"], context.userdata.lines.FREEZE_UNKNOWN))
                if outcome.result["late"] == "frozen":
                    await self._refresh_cards()
                else:  # not known to be frozen: do not keep telling the model the old status; the next turn fetches again
                    self._cards = None
                raise StopResponse()
            if held_by_person(outcome.result):  # a person took the call during the read-back: nothing ran, they handle it
                raise StopResponse()
            if "refused" in outcome.result:  # the bank refused after a yes, or was down: said by code, the model says no more
                context.session.say(context.userdata.lines.FREEZE_FAILED)
                raise StopResponse()
            over = None
            # said by code, as the read-back was; the result is for the history, and asks for no model reply
            context.session.say(context.userdata.lines.frozen_line(kind, last4))
            await self._refresh_cards()
            return ToolResult(f"The {kind} card ending {last4} was frozen and the system has already told the caller. "
                              "Do not repeat it.", reply_required=False)
        finally:
            # every way the confirmation can end, while the freeze lock is still held, so the next request finds the agent
            # step. Only while call-state still shows the confirm step: after a yes it moved the position itself.
            if over is not None:
                if engine is not None:
                    await engine.confirm_over(over)
                else:
                    await confirm_over_without_engine(client, over)

    @staticmethod
    async def _ordered(client, card: str) -> bool | None:
        """Whether the card has an order, through list_cards; None when it cannot be read in STATUS_WAIT seconds."""
        try:
            r = await asyncio.wait_for(client.list_cards(), STATUS_WAIT)
            return next(c["ordered"] for c in r["cards"] if c["card"] == card)
        except Exception as e:
            log.warning("card order status unreadable: %s", type(e).__name__)
            return None

    @staticmethod
    async def _status(client, card: str) -> str | None:
        """The card's status through the existing list_cards path (verified, audited, under call-state's lock); None
        when it cannot be read in STATUS_WAIT seconds."""
        try:
            r = await asyncio.wait_for(client.list_cards(), STATUS_WAIT)
            return next(c["status"] for c in r["cards"] if c["card"] == card)
        except Exception as e:
            log.warning("card status unreadable: %s", type(e).__name__)
            return None

    @function_tool
    @timed_tool
    async def recall_memory(self, context: RunContext[CallDeps], query: str) -> str:
        """Search this caller's earlier calls. Call it whenever the caller asks about an earlier call: the service checks who
        the caller is and refuses when it must.

        Args:
            query: a few keywords
        """
        try:
            if context.userdata.client.guard_unsent:  # a flagged turn not yet recorded in call-state: fail closed
                return self._refusal({"refused": "call locked"})
            async with self.checking(context):
                entries = await context.userdata.memory.recall(query)
            log.info("call %s: recall_memory returned %d entries", context.userdata.call_id, len(entries))  # a count only
            return format_memory(entries)
        except httpx.HTTPStatusError as e:  # the service refuses an unverified caller with 403 "caller not verified"
            if e.response.status_code == 403 and "not verified" in e.response.text:
                return self._refusal({"refused": "caller unverified"})
            if e.response.status_code == 403 and "call locked" in e.response.text:
                return self._refusal({"refused": "call locked"})
            return "Earlier calls are not available right now."
        except Exception as e:
            log.warning("call %s: recall failed: %s", context.userdata.call_id, type(e).__name__)
            return "Earlier calls are not available right now."

    @function_tool
    @timed_tool
    async def order_replacement_card(self, context: RunContext[CallDeps], card: str) -> str | ToolResult:
        """Ask to order a replacement for a card. The system reads it back to the caller, waits for their yes and orders it itself.

        Args:
            card: the card handle from list_cards, for example card-1
        """
        if not self._claim_turn("action"):
            raise StopResponse()
        if ("order", card) in self._asked:  # the same card twice in one turn: one confirmation (a freeze of it is another)
            raise StopResponse()
        self._asked.add(("order", card))
        async with context.userdata.freeze_lock:  # one confirmation at a time per call: call-state holds one pending record
            if self._dropped:  # as request_freeze: the caller did not answer the earlier question, so this one is not asked
                if not self._told:
                    self._told = True
                    context.session.say(context.userdata.lines.ORDER_OTHER_DROPPED)
                raise StopResponse()
            return await self._order(context, card)

    async def _order(self, context, card: str) -> str | ToolResult:
        """As _freeze: call-state records the ask, the caller's yes is recorded by code, then call-state runs the order once."""
        client, engine = context.userdata.client, context.userdata.engine
        fl = {} if engine is None else {"flow": True}

        async def seen(call):
            r = await call
            if engine is not None and isinstance(r, dict) and r.get("flow"):
                await engine.observed(r["flow"])
            return r
        try:
            async with self.checking(context):
                r = await seen(client.request_order_card(card, **fl))
        except Exception as e:
            await _release_confirm(client, engine)
            bank_down(context, e)
        if r.get("refused") == "already ordered":  # said by code, as FREEZE_ALREADY; the model says no more
            context.session.say(context.userdata.lines.ORDER_ALREADY)
            raise StopResponse()
        if held_by_person(r):
            raise StopResponse()
        if "refused" in r:
            return self._refusal(r)
        if (picked := await held_for_review(context, r, card, r["kind"], r["last4"])) is None:
            raise StopResponse()  # rejected, timed out or cancelled: said by code, nothing was ordered
        card, kind, last4 = picked
        over: str | None = "failed"  # what call-state is told if the confirmation ends without an order (None: it ran)
        try:
            try:
                text = lines.order_readback(kind, last4)
                playing = None if engine is None else engine.entered_after(text)
                async def order():
                    try:
                        return await seen(client.order_card(card, **fl))
                    except Exception as e:  # a timeout or lost connection: the bank may have ordered it. Ask it, once.
                        log.warning("call %s: order request failed: %s", context.userdata.call_id, type(e).__name__)
                        return {"late": await self._ordered(client, card)}
                for _ in range(MAX_CORRECTIONS + 1):  # a colleague corrected the card: the yes for the old one was refused, ask again
                    outcome = await ConfirmedAction(lines.order_readback(kind, last4), lambda: seen(client.confirm_order_card(card, **fl)), order,
                                                    decide=lambda t: answer(t, kind, last4), ask_again=lines.action_ask_again(),
                                                    on_playing=playing)
                    if (outcome.result or {}).get("refused") != "detail corrected" or (fixed := await corrected(client, context.userdata.call_id)) is None:
                        break
                    card, kind, last4 = fixed
                    context.session.say(lines.detail_corrected())
            except Exception as e:  # no read-back, or the task failed or was cancelled: nothing was ordered
                log.warning("call %s: order confirmation failed: %s", context.userdata.call_id, type(e).__name__)
                context.session.say(lines.action_failed())
                raise StopResponse()
            if outcome.result is None:
                self._dropped = not outcome.decided  # no answer: the other cards waiting are not asked
                over = "no" if outcome.decided else "unclear"
                if getattr(context.userdata, "mode", "active") == "passive":  # a person took the call and the read-back was cut: they handle it
                    raise StopResponse()
                context.session.say(lines.action_not_confirmed())
                raise StopResponse()
            if held_by_person(outcome.result):  # a person took the call during the read-back: nothing ran, they handle it
                raise StopResponse()
            late = outcome.result.get("late", "ran")
            if late is None:  # the request timed out after a yes and the bank could not be asked: say so, not "failed"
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
            if over is not None:  # only while call-state still shows the confirm step: after a yes it moved the position itself
                if engine is not None:
                    await engine.confirm_over(over)
                else:
                    await confirm_over_without_engine(client, over)
