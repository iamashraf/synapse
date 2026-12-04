"""The front-door agent: routes the caller to a team. It has no bank tools."""
from typing import Literal

from livekit.agents import RunContext, StopResponse, function_tool
from livekit.agents.llm import ToolResult

from synapse import specialists
from synapse.workers import lines, memory_offer
from synapse.workers import verify
from synapse.workers.base import CallDeps, SynapseAgent, expect_input, settle_expect, timed_tool, watch_keypad
from synapse.workers.closing import can_close, close
from synapse.workers.common import answer, record_dropped
from synapse.workers.confirm import ConfirmedAction
from synapse.workers.escalation_lines import UNAVAILABLE
from synapse.workers.human import ask_for_person
from synapse.workers.verify import offer_enrolment, run_verification


class FrontDoor(SynapseAgent):
    label = "front_door"

    async def on_user_turn_completed(self, turn_ctx, new_message):
        raw = new_message.text_content or ""  # before the guard may quote it
        await super().on_user_turn_completed(turn_ctx, new_message)
        await self._leave_at_keypad(raw, new_message)

    async def _leave_at_keypad(self, raw: str, new_message) -> None:
        """end_call is refused while the pad is open ("tell me when you're done" must not end the call), so a caller who gave
        up there could not leave. Code reads a plain goodbye (verify.leaving: it has no "done") and closes as end_call does,
        unless the keypad has just verified them: then the model carries on as usual."""
        try:
            deps = self.session.userdata
        except RuntimeError:  # no session (a hook run alone)
            return
        if getattr(deps, "expecting", "") != "pin" or not self._closes or verify.leaving(raw) != "left":  # a test double may hold no pad
            return
        await settle_expect(deps)
        if deps.expecting != "pin":
            return
        await expect_input(deps, "")
        if not can_close(deps, self.session):  # not a call the assistant can end (a chat leg, a person involved): the pad stays
            await expect_input(deps, "pin")
            return
        close(self.session, deps)
        record_dropped(self.session, new_message)  # the framework records nothing for a stopped turn
        raise StopResponse()

    @function_tool
    @timed_tool
    async def check_verification(self, context: RunContext) -> str | ToolResult:
        """Check how far the caller has verified. Returns only unverified, voice_verified or strong_verified."""
        try:
            async with self.checking(context):
                tier = (await self.session.userdata.client.get_record())["tier"]
        except Exception:
            self.session.say(self.session.userdata.lines.BANK_DOWN)
            raise StopResponse()
        if tier == "strong_verified":  # keypad callers: once per call, only with the flag
            await offer_enrolment(self.session.userdata, self.session)
            if await memory_offer.offer_after_verify(self.session.userdata, self.session):
                return ToolResult(tier, reply_required=False)  # the offer is the reply; the caller's answer comes next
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
        if self._claim is not None:  # another tool of this turn is running: two verification flows would share one microphone
            context.session.say(lines.FINISH_FIRST)
            raise StopResponse()
        self._claim_turn("verify")
        try:
            deps, session = context.userdata, context.session
            result = await run_verification(deps, level)
            if result == "verified: strong_verified":
                await offer_enrolment(deps, session)
                if await memory_offer.offer_after_verify(deps, session):
                    return ToolResult(result, reply_required=False)
            if deps.expecting == "pin":  # sent to the keypad: carry on once it verifies, without waiting for the caller to speak
                watch_keypad(deps, self)
            if result == verify._KEYPAD_TOLD:  # the step's own line told the caller the keypad steps: nothing more is said
                return ToolResult(result, reply_required=False)
            if result == verify._LEFT and self._closes and can_close(deps, session):  # as end_call: the feedback ask, then goodbye
                close(session, deps)
                return ToolResult(result, reply_required=False)
            if result == verify._PERSON:  # code queues the caller, as request_human does; with people off, says none can come
                if self._humans:
                    await ask_for_person(deps, session, "asked_for_person")
                else:
                    session.say(UNAVAILABLE)
                return ToolResult(result, reply_required=False)
            return result
        finally:
            self._claim = None  # the flow is over: a transfer in the same turn may follow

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
        except Exception:
            tier = "unverified"  # cannot read the tier: refuse
        if not specialists.tier_ok(tier, "forget_me"):  # code decides, from call-state's tier, never the model
            context.session.say(lines.FORGET_REFUSED)
            return ToolResult("not verified enough", reply_required=False)

        async def nothing() -> dict:
            return {}
        if scope == "voice":  # no memory is touched, so the hang-up write-back stays on
            try:
                outcome = await ConfirmedAction(lines.FORGET_VOICE_READBACK, nothing, deps.client.forget_voiceprint,
                                                decide=lambda text: answer(text, "", ""), ask_again=lines.FORGET_ASK_AGAIN)
            except Exception:
                context.session.say(lines.FORGET_PARTIAL)
                return ToolResult("partial", reply_required=False)
            result = outcome.result
            if result is None:
                return "cancelled"
            if "deleted" in result:  # False: nothing was enrolled, which is the state the caller asked for
                context.session.say(lines.FORGET_VOICE_OK)
                return ToolResult("done", reply_required=False)
            context.session.say(lines.FORGET_REFUSED if result.get("refused") == "tier too low" else lines.FORGET_PARTIAL)
            return ToolResult("not done", reply_required=False)
        try:  # a strict yes by code, as the freeze: the model never sees the answer
            outcome = await ConfirmedAction(lines.FORGET_READBACK, nothing, deps.client.forget_me,
                                            decide=lambda text: answer(text, "", ""), ask_again=lines.FORGET_ASK_AGAIN)
        except Exception:
            deps.forgotten = True  # data may be half gone: the hang-up must not write this call back; a retry still works
            context.session.say(lines.FORGET_PARTIAL)  # nothing was asked or the task failed: nothing is known to be deleted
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
        context.session.say(lines.FORGET_PARTIAL)  # also a bank-unavailable answer: never "done" while data may remain
        return ToolResult("partial", reply_required=False)
