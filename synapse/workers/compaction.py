"""Keeps one agent's context inside a token budget on a long call (spec 2026-12-02-long-call-context, ADR 0024).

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

from synapse.callmemory import CallMemory
from synapse.callstate.limits import env_setting
from synapse.tracing import emit_span
from synapse.workers.base import INSTRUCTIONS_ID, RECORD_WAIT, SynapseAgent
from synapse.workers.common import WITHHELD, audit_rows, safe_tool_result
from synapse.workers.escalation_lines import UNAVAILABLE
from synapse.workers.handoff import RollingSummary, handoff_note
from synapse.workers.human import hand_to_person

log = logging.getLogger(__name__)

# history tokens above the agent's first request; under 600 the kept turns alone would fill it
CONTEXT_HISTORY_BUDGET = env_setting("CONTEXT_HISTORY_BUDGET", "4000", int, 600)
TRIGGER = 0.85  # of the budget: compact before it is reached (ADR 0024)
HARD_STOP = 2.0  # history at this many budgets, or this many failed compactions in a row: compaction is not working
FAILED_STOP = 2
TAIL_TURNS = 4  # whole caller turns kept word for word (about 8 spoken lines)
REASON = "earlier turns summarised"
BLOCK_ID = "knowledge-block:"  # knowledge.BLOCK_ID: a passage message is not a caller turn (knowledge imports base, not this)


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
    out.items[:] = [i for i in out.items if not (i.type == "message" and "tier" in i.extra)]  # the note says the tier now
    out.items.insert(int(bool(out.items) and out.items[0].id == INSTRUCTIONS_ID), note)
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
        self._stopped = False  # handed to a person: no more compactions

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
        if self._stopped or not isinstance(agent, SynapseAgent) or (self._task is not None and not self._task.done()):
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
        if self.history() >= HARD_STOP * self.budget or self._failed >= FAILED_STOP:
            self._start(self._hand_over())
        elif self.over():
            self._start(self._compact())

    def _start(self, coro) -> None:
        self._task = asyncio.create_task(coro)
        self._background.add(self._task)
        self._task.add_done_callback(self._background.discard)

    async def _record(self) -> dict | None:
        try:
            return {**CallMemory().model_dump(), **await asyncio.wait_for(self._session.userdata.client.get_record(), RECORD_WAIT)}
        except Exception as e:  # the type only
            log.warning("call %s: compaction could not read the record: %s", self._session.userdata.call_id, type(e).__name__)
            return None

    async def _compact(self) -> None:
        before = self.history()
        fresh = await self._summary.now(2 * TAIL_TURNS)
        record = await self._record()
        agent = self._session.current_agent
        if record is None:
            self._failed += 1
            return
        if agent is not self._agent or not self._ready(agent, swap=True):  # busy again: tried at the next idle
            return
        await self._swap(agent, record, fresh, "context_budget", before)  # no await before this since the check

    async def _swap(self, agent, record: dict, fresh: bool, reason: str, before: int) -> llm.ChatContext:
        deps = self._session.userdata
        ctx, dropped = trimmed(agent.chat_ctx, handoff_note(record, REASON, deps.lines))
        await agent.update_chat_ctx(ctx)  # the library puts the instructions back (add_if_missing)
        self._seen = _requests(self._ledger)
        if not fresh:
            self._failed += 1
            reason = "summary_failed"
        else:
            self._failed = 0
            if record["summary"] and safe_tool_result(record["summary"], "call_record") == WITHHELD:
                reason = "summary_withheld"
        self._ledger.count("compactions" if fresh else "compaction_failed")
        self._event("success" if fresh else "error", reason, before, dropped)
        log.info("call %s: context compacted (%s): %d history tokens, %d lines dropped", deps.call_id, reason, before, dropped)
        return agent.chat_ctx.copy()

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

    async def rescue(self, agent) -> llm.ChatContext | None:
        """On the reply path after an overflow: the context compacted now from the stored summary (no model call, the
        caller is waiting), for one retry of the request. None when it cannot be rebuilt."""
        record = None if self._stopped else await self._record()
        if record is None:
            return None
        return await self._swap(agent, record, self._summary.current(2 * TAIL_TURNS), "context_overflow", self.history())

    async def _hand_over(self, reason: str = "context_limit") -> bool:
        """Code hands the caller to a person: compaction stopped working, or a compacted request still overflowed."""
        self._stopped = True
        self._event("error", reason, self.history())
        deps, session = self._session.userdata, self._session
        if await hand_to_person(deps, session, reason):
            return True
        if reason == "context_limit":  # the call can go on: compaction is retried no more, the caller is told
            session.say(UNAVAILABLE)
        return False

    async def give_up(self) -> bool:
        """A compacted request overflowed again: a person, or False (the caller hears the closing line)."""
        return await self._hand_over("context_overflow")
