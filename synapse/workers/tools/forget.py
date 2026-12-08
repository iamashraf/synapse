"""Delete the caller's saved data or voice profile, after a spoken yes and any review hold."""
import logging
from typing import Literal

from livekit.agents import RunContext, function_tool
from livekit.agents.llm import ToolResult

from synapse import tiers
from synapse.workers import lines
from synapse.workers.ability import Made
from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import answer
from synapse.workers.confirm import ActionOutcome, ConfirmedAction
from synapse.workers.review_hold import ReviewHold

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


@function_tool
@timed_tool
async def forget_me(host, context: RunContext[CallDeps], scope: Literal["voice", "everything"]) -> str | ToolResult:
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
    if not tiers.tier_ok(tier, "forget_me"):  # code decides from call-state's tier, never the model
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


def make_forget_me(host) -> Made:
    return Made(forget_me.__get__(host, type(host)))
