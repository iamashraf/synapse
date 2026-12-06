"""Keeps one agent's context inside a token budget on a long call (spec 2026-12-02-long-call-context).

Code, not the model, decides when and what to keep. History is the voice role's last request size minus the agent's
first request after it entered (prompt, tools, caller section, recall). Past 85% of CONTEXT_HISTORY_BUDGET, and only
while the call is idle, the agent's context becomes: its instructions, the record note a handoff carries (tier, facts,
done, pending, the running summary; handoff.handoff_note) and the last whole turns (the library's public
ChatContext.truncate, so a tool call keeps its output). The summary is the summariser role's (handoff.RollingSummary):
masked in and out and screened when placed. The library's own ChatContext._summarize is private and unmasked: not used.
"""
import asyncio
import logging

from livekit.agents import llm

from synapse.errlog import task_failed
from synapse.callmemory import CallMemory
from synapse.callstate.limits import env_setting
from synapse.tracing import emit_span
from synapse.workers.base import INSTRUCTIONS_ID, RECORD_WAIT, SynapseAgent
from synapse.workers.common import WITHHELD, audit_rows, safe_tool_result
from synapse.workers.handoff import RollingSummary, handoff_note
from synapse.workers.human import hand_to_person

log = logging.getLogger(__name__)

# history tokens above the agent's first request; under 600 the kept turns alone would fill it
CONTEXT_HISTORY_BUDGET = env_setting("CONTEXT_HISTORY_BUDGET", "4000", int, 600)
TRIGGER = 0.85  # of the budget: compact before it is reached
HARD_STOP = 2.0  # history at this many budgets, or this many failed compactions in a row: compaction is not working
FAILED_STOP = 2
TAIL_TURNS = 4  # whole caller turns kept word for word (about 8 spoken lines)
REASON = "earlier turns summarised"
PROMPT_ROOM = 4000  # tokens a request takes besides history: prefixes measured 930-1546, real requests up to 3042 (cache/04)
BLOCK_ID = "knowledge-block:"  # knowledge.BLOCK_ID: a passage message is not a caller turn (knowledge imports base, not this)


def fits(window: int | None, budget: int | None = None) -> bool:
    """History may reach HARD_STOP budgets before the hand-over: that and the prompt must fit the model's declared window
    (None: not declared, the provider's own limit applies and an overflow is handled on the reply path)."""
    return window is None or HARD_STOP * (budget or CONTEXT_HISTORY_BUDGET) + PROMPT_ROOM <= window


def _requests(ledger) -> int:
    u = ledger.agents().get("voice")
    return u.requests if u else 0


def open_tool_call(items) -> bool:
    outputs = {i.call_id for i in items if i.type == "function_call_output"}
    return any(i.type == "function_call" and i.call_id not in outputs for i in items)


def trimmed(ctx: llm.ChatContext, note: llm.ChatMessage, turns: int = TAIL_TURNS) -> tuple[llm.ChatContext, int]:
    """The context with only its last `turns` caller turns, whole (from a caller line on, tool calls and outputs kept),
    the note after the instructions. Returns it and the spoken lines dropped. A shorter context is kept whole."""
    out = ctx.copy()
    starts = [n for n, i in enumerate(out.items)
              if i.type == "message" and i.role == "user" and not i.id.startswith(BLOCK_ID)]
    spoken = sum(1 for i in out.items if i.type == "message" and i.role in ("user", "assistant"))
    if len(starts) > turns:
        out.truncate(max_items=len(out.items) - starts[-turns])  # public API: keeps the leading instructions
    goal = [i for i in ctx.items if i.type == "message" and i.extra.get("step_goal")][-1:]  # the current step's goal, kept
    # the note says the tier now
    out.items[:] = [i for i in out.items if not (i.type == "message" and ("tier" in i.extra or i.extra.get("step_goal")))]
    at = int(bool(out.items) and out.items[0].id == INSTRUCTIONS_ID)
    out.items[at:at] = [note, *goal]
    return out, spoken - sum(1 for i in out.items if i.type == "message" and i.role in ("user", "assistant"))


class Compactor:
    """One per call. `idle()` runs when the agent goes back to listening; `rescue()` on the reply path when the provider
    refused a request for its size. Every model-visible word it adds is the record note: data, quoted or withheld."""

    def __init__(self, session, summary: RollingSummary, ledger, background: set | None = None,
                 budget: int = CONTEXT_HISTORY_BUDGET):
        self._session, self._summary, self._ledger, self.budget = session, summary, ledger, budget
        self._background = background if background is not None else set()
        self._agent = None  # the agent the floor belongs to
        self._floor: int | None = None  # its first request's input tokens
        self._entry = 0  # voice requests before it entered
        self._seen = 0  # voice requests at the last swap: nothing is measured again until a new one
        self._failed = 0  # compactions in a row that had no current summary
        self._task: asyncio.Task | None = None
        self._check = False  # the first request after a swap is measured against the hard stop
        self._handed = False  # asked for a person once: compaction goes on, the hand-over is not asked again

    def history(self) -> int:
        return max(0, self._ledger.last_input("voice") - self._floor) if self._floor is not None else 0

    def over(self) -> bool:
        return self._floor is not None and self.history() >= TRIGGER * self.budget

    def _ready(self, agent, swap: bool = False) -> bool:
        """Idle: nothing the swap could cut into. Not while the agent talks or thinks, a confirmation runs (an AgentTask
        is the current agent), a PIN or a flow answer is awaited, a person holds the call, a transfer, bank request or
        person request was started this turn, or a tool call has no output yet. `swap`: also no speech in progress (the
        listening event comes while the last reply's handle is still finishing, so only the swap itself checks it)."""
        s = self._session
        deps = s.userdata
        engine, gate = getattr(deps, "engine", None), getattr(deps, "chat_gate", None)
        return (isinstance(agent, SynapseAgent) and agent is s.current_agent
                and s.agent_state == "listening" and not (swap and s.current_speech is not None and not s.current_speech.done())
                and deps.mode == "active"
                and not deps.expecting and agent._claim is None and not deps.freeze_lock.locked()
                and not getattr(getattr(engine, "realiser", None), "listening", False)
                and getattr(gate, "step", None) is None and not open_tool_call(agent.chat_ctx.items))

    def idle(self) -> None:
        """The agent went back to listening. Synchronous: one compaction or hand-over at a time."""
        agent = self._session.current_agent
        if not isinstance(agent, SynapseAgent) or (self._task is not None and not self._task.done()):
            return
        n = _requests(self._ledger)
        if agent is not self._agent:  # a new agent (a handoff, a resume): its own first request is the floor
            self._agent, self._floor, self._entry, self._seen, self._failed = agent, None, n, n, 0
        if self._floor is None:
            if n > self._entry:
                self._floor = self._ledger.last_input("voice")
            return
        if n <= self._seen or not self._ready(agent):
            return
        # stuck: a compacted context is still past the hard stop, or the summary keeps failing
        stuck = self._failed >= FAILED_STOP or (self._check and self.history() >= HARD_STOP * self.budget)
        self._check = False
        if stuck and not self._handed:
            self._start(self._hand_over())
        elif self.over():
            self._start(self._compact())

    def _start(self, coro) -> None:
        self._task = asyncio.create_task(coro)
        self._background.add(self._task)
        self._task.add_done_callback(self._background.discard)
        self._task.add_done_callback(task_failed("compaction"))

    async def _record(self) -> dict | None:
        try:
            return {**CallMemory().model_dump(), **await asyncio.wait_for(self._session.userdata.client.get_record(), RECORD_WAIT)}
        except Exception as e:  # the type only
            log.warning("call %s: compaction could not read the record: %s", self._session.userdata.call_id, type(e).__name__)
            return None

    async def _compact(self) -> None:
        before = self.history()
        fresh = await self._summary.now(TAIL_TURNS)  # a kept caller turn is at least one line
        record = await self._record()
        agent = self._session.current_agent
        if record is None:
            self._failed += 1
            return
        if agent is not self._agent or not self._ready(agent, swap=True):  # busy again: tried at the next idle
            return
        await self._swap(agent, record, fresh, "context_budget", before)  # no await before this since the check

    async def _swap(self, agent, record: dict, fresh: bool, reason: str, before: int) -> llm.ChatMessage:
        """Swap in the trimmed context; returns the note it carries."""
        deps = self._session.userdata
        note = handoff_note(record, REASON, deps.lines)
        ctx, dropped = trimmed(agent.chat_ctx, note)
        await agent.update_chat_ctx(ctx)  # the library puts the instructions back (add_if_missing)
        self._seen, self._check = _requests(self._ledger), True
        if not fresh:
            self._failed += not deps.forgotten  # a forgotten call has no summary by design: not a failure
            reason = "summary_failed"
        else:
            self._failed = 0
            if record["summary"] and safe_tool_result(record["summary"], "call_record") == WITHHELD:
                reason = "summary_withheld"
        self._ledger.count("compactions" if fresh else "compaction_failed")
        self._event("success" if fresh else "error", reason, before, dropped)
        log.info("call %s: context compacted (%s): %d history tokens, %d lines dropped", deps.call_id, reason, before, dropped)
        return note

    def _event(self, outcome: str, reason: str, before: int, dropped: int = 0) -> None:
        """Counts and a closed reason only, never text: one audit row and one span."""
        deps = self._session.userdata
        label = getattr(self._agent, "label", "")
        audit_rows(deps.call_id, label, [("turn.context", outcome, reason)])
        emit_span("context.compact", {"synapse.context.reason": reason, "synapse.context.before_tokens": before,
                                      "synapse.context.dropped_lines": dropped}, deps.call_id)

    def overflowed(self, e: Exception) -> bool:
        """The provider refused the request before any token for its size: a 413, or a 400 while history was over the
        trigger (the error body is blanked, so the status and the budget are all there is to go on)."""
        status = getattr(e, "status_code", None)
        return status == 413 or (status == 400 and self.over())

    async def rescue(self, agent, request: llm.ChatContext) -> llm.ChatContext | None:
        """On the reply path after an overflow: the agent's context compacted now from the stored summary (no model call,
        the caller is waiting), and the failed request trimmed the same way for one retry: it keeps this turn's tool calls
        and outputs and its per-turn notes, so nothing the turn did runs again. None when the record cannot be read."""
        record = await self._record()
        if record is None:
            return None
        note = await self._swap(agent, record, self._summary.current(TAIL_TURNS), "context_overflow", self.history())
        return trimmed(request, note)[0]

    async def _hand_over(self, reason: str = "context_limit") -> bool:
        """Code hands the caller to a person: compaction is not working, or a compacted request still overflowed. With
        nobody to take the call (or people off) nothing is said: the caller never asked, and the call goes on compacted."""
        self._handed = True
        self._event("error", reason, self.history())
        return await hand_to_person(self._session.userdata, self._session, reason)

    async def give_up(self) -> bool:
        """A compacted request overflowed again: a person, or False (the caller hears the closing line)."""
        return await self._hand_over("context_overflow")
