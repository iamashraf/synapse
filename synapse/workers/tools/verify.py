"""Verify the caller by voice or date of birth, and leave cleanly while the keypad is open."""
import functools
from typing import Literal

from livekit.agents import RunContext, StopResponse, function_tool
from livekit.agents.llm import ToolResult

from synapse.workers import lines, verify
from synapse.workers.ability import Made
from synapse.workers.base import CallDeps, expect_input, settle_expect, timed_tool, watch_keypad
from synapse.workers.closing import can_close, close
from synapse.workers.common import record_dropped
from synapse.workers.escalation_lines import UNAVAILABLE
from synapse.workers.human import ask_for_person
from synapse.workers.verify import offer_enrolment, run_verification


async def _leave_at_keypad(host, raw: str, new_message) -> None:
    """end_call is refused while the pad is open, so code reads a plain goodbye (verify.leaving) and closes as end_call
    does, unless the keypad has just verified the caller: then the model carries on."""
    try:
        deps = host.session.userdata
    except RuntimeError:
        return
    if getattr(deps, "expecting", "") != "pin" or not host._closes or verify.leaving(raw) != "left":
        return
    await settle_expect(deps)
    if deps.expecting != "pin":
        return
    await expect_input(deps, "")
    if not can_close(deps, host.session):
        await expect_input(deps, "pin")
        return
    close(host.session, deps)
    record_dropped(host.session, new_message)
    raise StopResponse()


def _keep_raw(host, new_message) -> None:
    host._raw = new_message.text_content or ""  # before the base hook masks or quotes it


async def _after_turn(host, turn_ctx, new_message) -> None:
    await _leave_at_keypad(host, host._raw, new_message)


@function_tool
@timed_tool
async def verify_caller(host, context: RunContext[CallDeps], level: Literal["voice", "strong"]) -> str | ToolResult:
    """Verify the caller. Call it when a transfer was refused because the caller must verify first. Use level voice
    for card services. Use strong only when the transfer says it needs it or the caller asks for the extra
    date-of-birth check.

    Args:
        level: voice, or strong for voice plus date of birth
    """
    if host._claim is not None:  # two verification flows would share one microphone
        context.session.say(lines.FINISH_FIRST)
        raise StopResponse()
    host._claim_turn("verify")
    try:
        deps, session = context.userdata, context.session
        result = await run_verification(deps, level)
        if result == "verified: strong_verified":
            await offer_enrolment(deps, session)
        if deps.expecting == "pin":
            watch_keypad(deps, host)
        if result == verify._KEYPAD_TOLD:
            return ToolResult(result, reply_required=False)
        if result == verify._LEFT and host._closes and can_close(deps, session):
            close(session, deps)
            return ToolResult(result, reply_required=False)
        if result == verify._PERSON:
            if host._humans:
                await ask_for_person(deps, session, "asked_for_person")
            else:
                session.say(UNAVAILABLE)
            return ToolResult(result, reply_required=False)
        return result
    finally:
        host._claim = None


def make_verify_caller(host) -> Made:
    return Made(verify_caller.__get__(host, type(host)), {"turn_start": functools.partial(_keep_raw, host), "before_turn": functools.partial(_after_turn, host)})
