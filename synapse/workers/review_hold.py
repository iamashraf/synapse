"""The caller's hold while a colleague reviews a pending action. Run by code: no model step, fixed lines only.

It says the hold line, a reassure line every REASSURE_S, and reads the review from call-state until a person decides, the
review closes, or its own deadline passes (the review's deadline plus GRACE_S). The caller's cancel phrase still works. The
action runs only on an approval call-state holds."""
import asyncio
import logging

from livekit.agents import AgentTask, StopResponse

from synapse.errlog import task_failed
from synapse.workers import lines
from synapse.workers.common import guard_turn_held, held_screen, keep_held_turn
from synapse.workers.human import turn_hook
from synapse.workers.waiting import is_cancel

log = logging.getLogger(__name__)
POLL_S = 1.0
REASSURE_S = 30.0
GRACE_S = 5.0
MAX_HOLD_S = 300.0  # a hold never waits longer than this, whatever call-state said
DECIDED = ("approved", "edited", "rejected", "timeout", "cancelled", "abandoned", "superseded")


class ReviewHold(AgentTask[dict]):
    def __init__(self, client, rid: str, deadline_in: float):
        super().__init__(instructions="Hold for a colleague's review by code. No model reply.", tools=[], llm=None,
                         turn_handling={"preemptive_generation": {"enabled": False}})
        self._client, self._rid = client, rid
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
        while loop.time() < end and not self.done():
            try:
                r = await self._client.review(self._rid)
                if r.get("state") in DECIDED:
                    return self._finish(r)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("review read failed: %s", type(e).__name__)
            if self.done():
                return
            if loop.time() - told >= self._reassure and getattr(self.session.userdata, "fault", None) is None:
                told = loop.time()
                self.session.say(lines.review_reassure(), allow_interruptions=False)
            await asyncio.sleep(self._poll)
        self._finish({"state": "timeout"})

    async def on_exit(self) -> None:
        if self._watch is not None and self._watch is not asyncio.current_task():
            self._watch.cancel()  # the hold can end by a path other than _finish: the poll must not outlive it

    def _finish(self, outcome: dict) -> None:
        if self.done():
            return
        if self._watch is not None and self._watch is not asyncio.current_task():
            self._watch.cancel()
        self.complete(outcome)

    @turn_hook
    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        raw = new_message.text_content or ""
        flagged = guard_turn_held(new_message, self.session.userdata)  # masks the message before it is recorded
        keep_held_turn(self, new_message)
        if getattr(self.session.userdata, "fault", None) is not None:
            pass
        elif flagged:
            found = held_screen(self.session.userdata, raw)
            await self.session.userdata.client.guard_flag(found.kind, found.reasons)
        elif is_cancel(raw) and not self.done():
            try:
                await self._client.review_cancel(self._rid)
                self._finish({"state": "cancelled"})
            except Exception as e:
                log.warning("review cancel failed: %s", type(e).__name__)
        raise StopResponse()
