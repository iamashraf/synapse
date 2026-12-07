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

log = logging.getLogger(__name__)
STATUS_WAIT = 3.0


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


class LostCard(AccountTools, SynapseAgent):
    label = "lost_card"

    def __init__(self, **kw):
        super().__init__(**kw)
        self._asked: set[str | tuple[str, str]] = set()  # cards a freeze (or ("order", card)) was requested for this turn
        self._dropped = self._told = False  # this turn's later requests were dropped (and the caller told)
        self._cards: str | None = None  # the cards text for the instructions; None until fetched for this verification

    async def _facts(self, tier: str) -> str:
        """The caller's cards, once per verification. A failed fetch leaves the text empty and is not retried."""
        if tier == "unverified":
            self._cards = None
            return ""
        if self._cards is None:
            self._cards = ""
            try:
                r = await asyncio.wait_for(self.session.userdata.client.list_cards(), STATUS_WAIT)
                self._cards = "" if "refused" in r else lines.cards_note(r["cards"])
            except Exception as e:
                log.warning("call %s: could not fetch the cards: %s", self.session.userdata.call_id, type(e).__name__)
        return self._cards

    async def _refresh_cards(self) -> None:
        """After a freeze: the cards text again, so it shows the new status. Best effort."""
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
            hint = self.session.userdata.lines.KEYPAD_HINT
        except (RuntimeError, AttributeError):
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
        if not self._claim_turn("action"):
            raise StopResponse()
        if card in self._asked:
            raise StopResponse()
        self._asked.add(card)
        # one confirmation at a time per call: call-state has a single pending entry
        async with context.userdata.freeze_lock:
            if self._dropped:
                if not self._told:
                    self._told = True
                    context.session.say(context.userdata.lines.FREEZE_OTHER_DROPPED)
                raise StopResponse()
            return await self._freeze(context, card)

    async def _freeze(self, context, card: str) -> str | ToolResult:
        client, engine = context.userdata.client, context.userdata.engine
        fl = {} if engine is None else {"flow": True}

        async def seen(call):
            r = await call
            if engine is not None and isinstance(r, dict) and r.get("flow"):
                await engine.observed(r["flow"])
            return r
        try:
            async with self.checking(context):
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
            return self._refusal(r)
        if (picked := await held_for_review(context, r, card, r["kind"], r["last4"])) is None:
            raise StopResponse()
        card, kind, last4 = picked

        async def freeze():
            try:
                return await seen(client.freeze_card(card, **fl))
            except Exception as e:
                log.warning("call %s: freeze request failed: %s", context.userdata.call_id, type(e).__name__)
                return {"late": await self._status(client, card)}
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
                self._dropped = not outcome.decided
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
                    await self._refresh_cards()
                else:
                    self._cards = None
                raise StopResponse()
            if held_by_person(outcome.result):
                raise StopResponse()
            if "refused" in outcome.result:
                context.session.say(context.userdata.lines.FREEZE_FAILED)
                raise StopResponse()
            over = None
            context.session.say(context.userdata.lines.frozen_line(kind, last4))
            await self._refresh_cards()
            return ToolResult(f"The {kind} card ending {last4} was frozen and the system has already told the caller. "
                              "Do not repeat it.", reply_required=False)
        finally:
            # while the freeze lock is held, so the next request finds the agent step
            if over is not None:
                if engine is not None:
                    await engine.confirm_over(over)
                else:
                    await confirm_over_without_engine(client, over)

    @function_tool
    @timed_tool
    async def open_dispute(self, context: RunContext[CallDeps], txn: str, reason: str) -> str | ToolResult:
        """Ask to open a dispute on one of the caller's transactions. The system reads it back to the caller, waits for their yes and opens it itself.

        Args:
            txn: the transaction handle from list_transactions, for example txn-2
            reason: why the caller disputes it, in a few of their own words
        """
        if not self._claim_turn("action"):
            raise StopResponse()
        if ("dispute", txn) in self._asked:
            raise StopResponse()
        self._asked.add(("dispute", txn))
        async with context.userdata.freeze_lock:  # one confirmation at a time per call: call-state holds one pending record
            if self._dropped:
                raise StopResponse()
            return await self._dispute(context, txn, reason)

    async def _dispute(self, context, txn: str, reason: str) -> str | ToolResult:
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
            async with self.checking(context):
                r = await seen(client.request_dispute(txn, reason, **fl))
        except Exception as e:
            await _release_confirm(client, engine)
            bank_down(context, e)
        if held_by_person(r):
            raise StopResponse()
        if "refused" in r:
            return self._refusal(r)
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
                self._dropped = not outcome.decided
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
        """The card's status through list_cards; None when it cannot be read in STATUS_WAIT seconds."""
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
            log.info("call %s: recall_memory returned %d entries", context.userdata.call_id, len(entries))
            return format_memory(entries)
        except httpx.HTTPStatusError as e:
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
        if ("order", card) in self._asked:
            raise StopResponse()
        self._asked.add(("order", card))
        async with context.userdata.freeze_lock:  # one confirmation at a time per call: call-state holds one pending record
            if self._dropped:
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
        if r.get("refused") == "already ordered":
            context.session.say(context.userdata.lines.ORDER_ALREADY)
            raise StopResponse()
        if held_by_person(r):
            raise StopResponse()
        if "refused" in r:
            return self._refusal(r)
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
                        return {"late": await self._ordered(client, card)}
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
                self._dropped = not outcome.decided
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
