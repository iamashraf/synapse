"""The caller's hold while a colleague reviews a pending action. Run by code: no model step, fixed lines only.

It says the hold line, a reassure line every REASSURE_S, and reads the review from call-state until a person decides, the
review closes, or its own deadline passes (the review's deadline plus GRACE_S), so a call-state that stops answering can never
hang the call. The caller's cancel phrase still works. The gate stays on the server: whatever this task ends with, the action
runs only on an approval call-state holds."""
import asyncio
import logging

from livekit.agents import AgentTask, StopResponse

from synapse.errlog import task_failed
from synapse.workers import lines
from synapse.workers.common import guard_kind, guard_rules, guard_turn
from synapse.workers.waiting import is_cancel

log = logging.getLogger(__name__)
POLL_S = 1.0
REASSURE_S = 30.0
GRACE_S = 5.0
MAX_HOLD_S = 300.0  # the rules file's longest deadline: a hold never waits longer than this, whatever call-state said
DECIDED = ("approved", "edited", "rejected", "timeout", "cancelled", "abandoned", "superseded")


class ReviewHold(AgentTask[dict]):
    def __init__(self, client, rid: str, deadline_in: float):
        super().__init__(instructions="Hold for a colleague's review by code. No model reply.", tools=[], llm=None,
                         turn_handling={"preemptive_generation": {"enabled": False}})
        self._client, self._rid = client, rid
        # read at run time, so a test can shorten them
        self._limit = min(max(0.0, deadline_in), MAX_HOLD_S) + GRACE_S
        self._poll, self._reassure = POLL_S, REASSURE_S
        self._watch: asyncio.Task | None = None

    async def on_enter(self) -> None:
        self.session.say(lines.review_hold(), allow_interruptions=False)
        self._watch = asyncio.create_task(self._wait())
        self._watch.add_done_callback(task_failed("review hold"))

    async def _wait(self) -> None:
        loop = asyncio.get_running_loop()
        end, told = loop.time() + self._limit, loop.time()
        while loop.time() < end:
            try:
                r = await self._client.review(self._rid)
                if r.get("state") in DECIDED:
                    return self._finish(r)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # keep holding: the deadline below still ends the wait. The type only
                log.warning("review read failed: %s", type(e).__name__)
            if loop.time() - told >= self._reassure and getattr(self.session.userdata, "fault", None) is None:
                told = loop.time()
                self.session.say(lines.review_reassure(), allow_interruptions=False)
            await asyncio.sleep(self._poll)
        self._finish({"state": "timeout"})  # call-state times the review out too; nothing runs without its approval

    def _finish(self, outcome: dict) -> None:
        if self.done():
            return
        if self._watch is not None and self._watch is not asyncio.current_task():
            self._watch.cancel()
        self.complete(outcome)

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        raw = new_message.text_content or ""
        flagged = guard_turn(new_message, self.session.userdata.call_id)  # masks the message before it is recorded
        # the framework drops a turn that stops the response, so it is recorded here, as ConfirmedAction does
        self._chat_ctx.items.append(new_message)
        self.session._conversation_item_added(new_message)
        if getattr(self.session.userdata, "fault", None) is not None:  # a fault handed the call to a person: no turn is handled
            pass
        elif flagged:  # screened as any turn: an injection still locks the call
            await self.session.userdata.client.guard_flag(guard_kind(raw), guard_rules(raw))
        elif is_cancel(raw) and not self.done():
            try:
                await self._client.review_cancel(self._rid)
                self._finish({"state": "cancelled"})
            except Exception as e:  # the review may have been decided meanwhile: the next read says what is true
                log.warning("review cancel failed: %s", type(e).__name__)
        raise StopResponse()  # no model step while held; the words are not an answer to anything
