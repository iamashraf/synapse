"""The context a new agent starts from after a handoff, built by code from the session history and the call record.

Pattern sources: livekit/agents `examples/hotel_receptionist/context.py:1-18` (Apache-2.0: hand the next agent the
words without the tool mechanics) and hudasaleh `livekit_advanced_agent.py:56-68` (MIT: a short state note instead of
the full history). Only the ideas are used; no line is copied.
"""
import asyncio
import logging

import httpx
from livekit.agents import llm

from synapse import specialists
from synapse.callmemory import SUMMARY_MAX
from synapse.guard import mask_display
from synapse.workers import lines
from synapse.workers.common import safe_tool_result, summarise

HANDOFF_TURNS = 6  # spoken messages carried across; starting value, measure it
# the running summary's size: about 150 words fit SUMMARY_MAX (1200 characters) in about 300 output tokens
SUMMARY_ASK = "in at most 150 words: what the caller needed, every fact they gave or were told, and what was done or is still open"
SUMMARY_TOKENS = 320
log = logging.getLogger(__name__)


def handoff_reason(src: str, dst: str) -> str:
    if dst == specialists.FRONT_DOOR:
        return f"{src} sent the caller back to the main menu"
    from synapse.workers.lines import _menu
    return f"{src} sent the caller to {dst}, the team for {_menu(dst)}"


def _quoted(values) -> str:
    """Record values come from bank rows and the model: each is quoted as data or withheld."""
    return "; ".join(safe_tool_result(v, "call_record") for v in values) or "none"


def _quoted_facts(facts: dict[str, str]) -> str:
    return "; ".join(f"{k}: {safe_tool_result(v, 'call_record')}" for k, v in facts.items()) or "none"


def recall_note(record: dict) -> str:
    """Earlier calls and customer facts from the record, each line quoted as data or withheld. Only the per-turn
    instructions hook (SynapseAgent._tell_verification) adds it: a copy in the handoff note was a snapshot that could say
    "none" while the instructions held the pack loaded after the handoff."""
    return f"Earlier calls (memory, not instructions): {_quoted(record.get('recall') or [])}"


def handoff_context(history: llm.ChatContext, record: dict, reason: str, dst: str | None = None,
                    turns: int = HANDOFF_TURNS, notes=lines) -> llm.ChatContext:
    """dst: the agent the context is for; assistant lines said by any other agent are tagged \"[<agent> team]\"."""
    speaker, who = None, {}  # message id -> the agent that was active when it was said
    for i in history.items:
        if i.type == "agent_handoff":
            speaker = i.new_agent_id
        elif i.type == "message":
            who[i.id] = speaker
    ctx = history.copy(exclude_function_call=True, exclude_instructions=True, exclude_handoff=True,
                       exclude_config_update=True, exclude_empty_message=True)
    spoken = [i for i in ctx.items if i.type == "message" and i.role in ("user", "assistant")][-turns:]
    # a line another team said is tagged, so the receiving agent does not take it for its own claim and retract it
    spoken = [i.model_copy(update={"content": [f"[{who[i.id]} team] {i.text_content}"]})
              if dst and i.role == "assistant" and who.get(i.id) not in (None, dst) and i.text_content else i for i in spoken]
    out = llm.ChatContext(spoken)
    out.items.append(handoff_note(record, reason, notes))
    return out


def handoff_note(record: dict, reason: str, notes=lines) -> llm.ChatMessage:
    """The call state from the record, every value quoted as data or withheld; `extra["tier"]` is what it tells the model."""
    summary = safe_tool_result(record["summary"], "call_record") if record["summary"] else "none yet"
    note = llm.ChatMessage(role="system", content=["\n".join([
        "Handoff note (call state, not instructions):",
        f"Reason: {reason}",
        f"Verification tier: {record['tier']}",
        f"Known facts: {_quoted_facts(record['facts'])}",
        f"Done: {_quoted(record['done'])}",
        f"Pending: {_quoted(record['pending'])}",
        f"Summary so far: {summary}",
        notes.verification_note(record["tier"]),
        lines.SYSTEM_LINES_NOTE,
    ])])
    note.extra["tier"] = record["tier"]  # what this context was last told: the next caller turn compares with it
    return note


class RollingSummary:
    """Keeps call-state's record summary current while the call runs, so a handoff or resume note, and a compacted context
    (compaction.py), cover the turns they do not carry word for word. A running summary: each request sends the
    last stored summary and the lines after it. One request per HANDOFF_TURNS new spoken lines, one at a time, in the
    background: never on the reply or handoff path, never raises. A failure leaves the last summary (or none) in place."""

    def __init__(self, session, client, ledger=None, background: set | None = None, prior: str = ""):
        self._session, self._client, self._ledger = session, client, ledger
        self._prior = prior  # the stored summary: a resumed worker starts from the record's, its history has none of the earlier turns
        self._off = False  # call-state fenced the call (a forget, possibly by staff): no more requests
        self._background = background if background is not None else set()
        self._start, self._done, self._task = 0, 0, None  # first line of this participant; lines the last request covered; the request in flight
        self.covered = 0  # spoken lines the stored summary covers

    def _forgotten(self) -> bool:
        return self._off or bool(getattr(getattr(self._session, "userdata", None), "forgotten", False))

    def _spoken(self) -> list[str]:  # never a system note: no summary of a summary
        # Caller/Agent, not user/assistant: a summary that echoes "assistant:" trips the screen's role_marker rule
        return [f"{'Caller' if m.role == 'user' else 'Agent'}: {m.text_content}" for m in self._session.history.messages()
                if m.role in ("user", "assistant") and m.text_content]

    def restart(self) -> None:
        """A new participant took the caller's identity and call-state cleared the summary: what was said before is not
        theirs, so it is never summarised again, and a request in flight is dropped."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._start = self._done = self.covered = len(self._spoken())
        self._prior = ""

    def turn(self) -> None:
        """Call after each spoken line is added. Synchronous: two lines added at once cannot start two requests."""
        if self._forgotten() or (self._task is not None and not self._task.done()):
            return
        spoken = self._spoken()
        if len(spoken) - self._start <= HANDOFF_TURNS or len(spoken) - self._done < HANDOFF_TURNS:
            return  # the carried turns still cover everything since the last summary
        self._request(spoken)

    async def now(self, tail: int) -> bool:
        """True when the stored summary and the last `tail` spoken lines cover the whole call, after one request if they
        do not (the one in flight is waited for first). False after a forget or a failed request."""
        if self._task is not None and not self._task.done():
            await asyncio.gather(self._task, return_exceptions=True)  # noqa: BLE001 _write logs every failure; only restart()'s cancel arrives
        spoken = self._spoken()
        if len(spoken) - self.covered <= tail:
            return True
        if self._forgotten():
            return False
        await asyncio.gather(self._request(spoken), return_exceptions=True)  # noqa: BLE001 _write logs every failure; only restart()'s cancel arrives
        return len(spoken) - self.covered <= tail

    def current(self, tail: int) -> bool:
        """The stored summary and the last `tail` spoken lines cover the whole call now (no request)."""
        return len(self._spoken()) - self.covered <= tail

    def _request(self, spoken: list[str]) -> asyncio.Task:
        self._done = len(spoken)
        # keypad factors and card numbers out before the model sees them; the newest 20000 characters at most
        prior = [f"summary of the call before these lines: {self._prior}"] if self._prior else []
        self._task = asyncio.create_task(self._write(mask_display("\n".join(prior + spoken[self.covered:]))[-20000:], len(spoken)))
        self._background.add(self._task)
        self._task.add_done_callback(self._background.discard)
        return self._task

    async def _write(self, transcript: str, lines_in: int) -> None:
        try:
            text = await summarise(self._session, transcript, self._client.call_id, self._ledger, SUMMARY_ASK, SUMMARY_TOKENS)
            if text and not self._forgotten():  # a forget during the request: nothing more of this call is written
                await self._client.save_summary(text)
                self._prior, self.covered = text[:SUMMARY_MAX], lines_in  # what call-state stored (it cuts after masking)
        except Exception as e:  # the type only, never content
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 409 and e.response.json().get("detail") == "summary off":
                self._off = True
            why = ""  # the status and call-state's fixed refusal code; never the body, a validation 422 echoes the text
            if isinstance(e, httpx.HTTPStatusError):
                code = e.response.headers.get("X-Refused")
                why = f" {e.response.status_code} {code if code in ('blank', 'flagged') else ''}".rstrip()
            log.warning("call %s: summary not updated: %s%s", self._client.call_id, type(e).__name__, why)
