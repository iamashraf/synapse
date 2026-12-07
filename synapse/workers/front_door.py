"""The front-door agent: routes the caller to a team. It has no bank tools."""
import logging
from typing import Literal

from livekit.agents import RunContext, StopResponse, function_tool
from livekit.agents.llm import ToolResult

from synapse import specialists
from synapse.workers import lines
from synapse.workers import verify
from synapse.workers.base import CallDeps, SynapseAgent, expect_input, settle_expect, timed_tool, watch_keypad
from synapse.workers.closing import can_close, close
from synapse.workers.common import answer, record_dropped
from synapse.workers.confirm import ActionOutcome, ConfirmedAction
from synapse.workers.escalation_lines import UNAVAILABLE
from synapse.workers.human import ask_for_person
from synapse.workers.review_hold import ReviewHold
from synapse.workers.verify import offer_enrolment, run_verification

log = logging.getLogger(__name__)


async def after_review(context, held: dict, run):
    """The caller said yes, and a review rule holds the forget for a person: hold the caller (fixed lines only) until the
    decision. Approved: run it now (call-state checks the approval and the yes again). Anything else: the fixed line, None."""
    deps = context.userdata
    try:
        out = await ReviewHold(deps.client, held["id"], float(held["deadline_in"]))
    except Exception as e:  # nothing runs without call-state's approval
        log.warning("call %s: forget review hold failed: %s", deps.call_id, type(e).__name__)
        out = {"state": "timeout"}
    if getattr(deps, "fault", None) is not None:
        return None
    if out.get("state") == "approved":
        return await run()
    if out.get("state") != "superseded":
        context.session.say({"rejected": lines.review_rejected(), "cancelled": lines.review_cancelled()}.get(
            out.get("state"), lines.review_timeout()))
    return None


class FrontDoor(SynapseAgent):
    label = "front_door"

    async def on_user_turn_completed(self, turn_ctx, new_message):
        raw = new_message.text_content or ""
        await super().on_user_turn_completed(turn_ctx, new_message)
        await self._leave_at_keypad(raw, new_message)

    async def _leave_at_keypad(self, raw: str, new_message) -> None:
        """end_call is refused while the pad is open, so code reads a plain goodbye (verify.leaving) and closes as end_call
        does, unless the keypad has just verified the caller: then the model carries on."""
        try:
            deps = self.session.userdata
        except RuntimeError:
            return
        if getattr(deps, "expecting", "") != "pin" or not self._closes or verify.leaving(raw) != "left":
            return
        await settle_expect(deps)
        if deps.expecting != "pin":
            return
        await expect_input(deps, "")
        if not can_close(deps, self.session):
            await expect_input(deps, "pin")
            return
        close(self.session, deps)
        record_dropped(self.session, new_message)
        raise StopResponse()

    @function_tool
    @timed_tool
    async def check_verification(self, context: RunContext) -> str | ToolResult:
        """Check how far the caller has verified. Returns only unverified, voice_verified or strong_verified."""
        try:
            async with self.checking(context):
                tier = (await self.session.userdata.client.get_record())["tier"]
        except Exception as e:
            log.warning("call %s: check_verification: tier unreadable: %s", getattr(self.session.userdata, "call_id", "?"), type(e).__name__)
            self.session.say(self.session.userdata.lines.BANK_DOWN)
            raise StopResponse()
        if tier == "strong_verified":
            await offer_enrolment(self.session.userdata, self.session)
        return tier

    @function_tool
    @timed_tool
    async def verify_caller(self, context: RunContext[CallDeps], level: Literal["voice", "strong"]) -> str | ToolResult:
        """Verify the caller. Call it when a transfer was refused because the caller must verify first. Use level voice
        for card services. Use strong only when the transfer says it needs it or the caller asks for the extra
        date-of-birth check.

        Args:
            level: voice, or strong for voice plus date of birth
        """
        if self._claim is not None:  # two verification flows would share one microphone
            context.session.say(lines.FINISH_FIRST)
            raise StopResponse()
        self._claim_turn("verify")
        try:
            deps, session = context.userdata, context.session
            result = await run_verification(deps, level)
            if result == "verified: strong_verified":
                await offer_enrolment(deps, session)
            if deps.expecting == "pin":
                watch_keypad(deps, self)
            if result == verify._KEYPAD_TOLD:
                return ToolResult(result, reply_required=False)
            if result == verify._LEFT and self._closes and can_close(deps, session):
                close(session, deps)
                return ToolResult(result, reply_required=False)
            if result == verify._PERSON:
                if self._humans:
                    await ask_for_person(deps, session, "asked_for_person")
                else:
                    session.say(UNAVAILABLE)
                return ToolResult(result, reply_required=False)
            return result
        finally:
            self._claim = None

    @function_tool
    @timed_tool
    async def forget_me(self, context: RunContext[CallDeps], scope: Literal["voice", "everything"]) -> str | ToolResult:
        """Call when the caller asks to delete their saved data or their voice profile. Use scope voice for "forget my voice", "delete my voiceprint", "stop recognising my voice" (deletes only the voice profile and the consent to it). Use scope everything for "forget me" (deletes the saved data from earlier calls and the voice profile). Both ask for a spoken yes first.

        Args:
            scope: voice for the voice profile only, everything for all of it
        """
        deps = context.userdata
        try:
            tier = (await deps.client.get_record())["tier"]
        except Exception as e:
            log.warning("call %s: forget: tier unreadable, refused: %s", deps.call_id, type(e).__name__)
            tier = "unverified"
        if not specialists.tier_ok(tier, "forget_me"):  # code decides from call-state's tier, never the model
            context.session.say(lines.FORGET_REFUSED)
            return ToolResult("not verified enough", reply_required=False)

        held: dict = {}  # a review rule's hold, from call-state's answer to the yes

        async def confirmed() -> dict:  # call-state records the yes; its forget routes refuse without it
            r = await deps.client.forget_confirm(scope)
            held.update(r.get("review") or {})
            return r

        def unless_held(run):  # a held forget runs after the review, outside the confirmation
            async def act() -> dict:
                return {"held": True} if held else await run()
            return act
        if scope == "voice":
            try:
                outcome = await ConfirmedAction(lines.FORGET_VOICE_READBACK, confirmed, unless_held(deps.client.forget_voiceprint),
                                                decide=lambda text: answer(text, "", ""), ask_again=lines.FORGET_ASK_AGAIN)
                result = outcome.result
                if result is not None and result.get("held"):
                    result = await after_review(context, held, deps.client.forget_voiceprint)
                    if result is None:
                        return ToolResult("not done", reply_required=False)
            except Exception as e:
                log.warning("call %s: forget voiceprint failed: %s", deps.call_id, type(e).__name__)
                context.session.say(lines.FORGET_PARTIAL)
                return ToolResult("partial", reply_required=False)
            if result is None:
                return "cancelled"
            if "deleted" in result:
                context.session.say(lines.FORGET_VOICE_OK)
                return ToolResult("done", reply_required=False)
            context.session.say(lines.FORGET_REFUSED if result.get("refused") == "tier too low" else lines.FORGET_PARTIAL)
            return ToolResult("not done", reply_required=False)
        try:
            outcome = await ConfirmedAction(lines.FORGET_READBACK, confirmed, unless_held(deps.client.forget_me),
                                            decide=lambda text: answer(text, "", ""), ask_again=lines.FORGET_ASK_AGAIN)
            if outcome.result is not None and outcome.result.get("held"):
                done = await after_review(context, held, deps.client.forget_me)
                if done is None:
                    return ToolResult("not done", reply_required=False)
                outcome = ActionOutcome(outcome.confirmed, done, outcome.decided)
        except Exception as e:
            log.warning("call %s: forget failed: %s", deps.call_id, type(e).__name__)
            deps.forgotten = True  # data may be half gone: the hang-up must not write this call back
            context.session.say(lines.FORGET_PARTIAL)
            return ToolResult("partial", reply_required=False)
        result = outcome.result
        if result is None:
            return "cancelled"
        if result.get("done") is True:
            deps.forgotten = True
            context.session.say(lines.FORGET_OK)
            return ToolResult("done", reply_required=False)
        if "refused" in result and result["refused"] == "tier too low":
            context.session.say(lines.FORGET_REFUSED)
            return ToolResult("not verified enough", reply_required=False)
        deps.forgotten = True
        context.session.say(lines.FORGET_PARTIAL)
        return ToolResult("partial", reply_required=False)
