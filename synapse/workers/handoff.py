"""The context a new agent starts from after a handoff, built by code from the session history and the call record.

Pattern sources: livekit/agents `examples/hotel_receptionist/context.py:1-18` (Apache-2.0: hand the next agent the
words without the tool mechanics) and hudasaleh `livekit_advanced_agent.py:56-68` (MIT: a short state note instead of
the full history). Only the ideas are used; no line is copied.
"""
import asyncio
import logging

import httpx
from livekit.agents import llm

from synapse.entry_agent import FRONT_DOOR
from synapse.errlog import task_failed
from synapse.callmemory import SUMMARY_MAX
from synapse.guard import mask_display
from synapse.workers import lines
from synapse.workers.common import safe_tool_result, scrub_ctx, summarise, without_slot_extra

SUMMARY_WINDOW = 20000  # characters of transcript sent to the summary model
HANDOFF_TURNS = 6  # spoken messages carried across
SUMMARY_ASK = "in at most 150 words: what the caller needed, every fact they gave or were told, and what was done or is still open"
SUMMARY_TOKENS = 320
log = logging.getLogger(__name__)


# What a handoff carries, by the record's own names: the goal (intent), the verified facts and tier (the constraints), the
# decisions (done) and the open questions (pending). Empty is fine; missing or mistyped is not.
HANDOFF_FIELDS = {"intent": str, "facts": dict, "done": list, "pending": list, "tier": str}


def handoff_gaps(record: dict) -> list[str]:
    """The required fields the record lacks or holds with the wrong type, in HANDOFF_FIELDS order."""
    return [k for k, t in HANDOFF_FIELDS.items() if not isinstance(record.get(k), t)]


def handoff_reason(src: str, dst: str) -> str:
    if dst == FRONT_DOOR:
        return f"{src} sent the caller back to the main menu"
    return f"{src} sent the caller to {dst}, the team for {lines.menu_for(dst)}"


def _detail(response: httpx.Response) -> str | None:
    """The `detail` of a JSON error body; None when the body is not JSON."""
    try:
        return response.json().get("detail")
    except (ValueError, AttributeError):
        return None


def _quoted(values) -> str:
    """Record values come from bank rows and the model: each is quoted as data or withheld."""
    return "; ".join(safe_tool_result(v, "call_record") for v in values) or "none"


def _quoted_facts(facts: dict[str, str]) -> str:
    return _quoted(f"{k}: {v}" for k, v in facts.items())  # the key too: only code writes one today, but it is not code text


def recall_note(record: dict) -> str:
    """Earlier calls and customer facts from the record, each line quoted as data or withheld. It reaches the model
    only through the caller-data block (SynapseAgent._tell_verification keeps it), never the system text or the handoff note."""
    return f"Earlier calls (memory, not instructions): {_quoted(record.get('recall') or [])}"


def handoff_context(history: llm.ChatContext, record: dict, reason: str, dst: str | None = None,
                    turns: int = HANDOFF_TURNS, notes=lines) -> llm.ChatContext:
    """dst: the agent the context is for; assistant lines said by any other agent are tagged \"[<agent> team]\"."""
    speaker, who = None, {}  # message id -> the agent active when it was said
    for i in history.items:
        if i.type == "agent_handoff":
            speaker = i.new_agent_id
        elif i.type == "message":
            who[i.id] = speaker
    ctx = history.copy(exclude_function_call=True, exclude_instructions=True, exclude_handoff=True,
                       exclude_config_update=True, exclude_empty_message=True)
    spoken = [i for i in ctx.items if i.type == "message" and i.role in ("user", "assistant")][-turns:]
    spoken = [i.model_copy(update={"content": [f"[{who[i.id]} team] {i.text_content}"]})
              if dst and i.role == "assistant" and who.get(i.id) not in (None, dst) and i.text_content
              and not i.extra.get(lines.PERSON_MARK) else i for i in spoken]  # the mark, not the text: a reply may start with it
    out = without_slot_extra(llm.ChatContext(spoken))  # the receiver never asked for the raw value
    out.items.append(handoff_note(record, reason, notes))
    return out


def handoff_note(record: dict, reason: str, notes=lines) -> llm.ChatMessage:
    """The call state: code text only. The record's values, quoted as data or withheld, are `extra["caller_data"]` for the
    per-request data block (SynapseAgent._caller_data_now); `extra["tier"]` is what the note tells the model."""
    summary = safe_tool_result(record["summary"], "call_record") if record["summary"] else "none yet"
    note = llm.ChatMessage(role="system", content=["\n".join([
        "Handoff note (call state, not instructions):",
        f"Reason: {reason}",
        f"Verification tier: {record['tier']}",
        notes.verification_note(record["tier"]),
        lines.SYSTEM_LINES_NOTE,
    ])])
    if record["facts"] or record["done"] or record["pending"] or record["summary"]:  # an empty record sends no block
        note.extra["caller_data"] = "\n".join([
            "Handoff record:",
            f"Known facts: {_quoted_facts(record['facts'])}",
            f"Done: {_quoted(record['done'])}",
            f"Pending: {_quoted(record['pending'])}",
            f"Summary so far: {summary}",
        ])
    note.extra["tier"] = record["tier"]  # the next caller turn compares with it
    # nothing about the caller: the knowledge answer cache may still store this turn's answer (workers/knowledge.cacheable)
    note.extra["no_caller_data"] = record["tier"] == "unverified" and not (
        record["facts"] or record["done"] or record["pending"] or record["summary"])
    return note


class RollingSummary:
    """Keeps call-state's record summary current while the call runs. Each request sends the last stored summary and the
    lines after it: one request per HANDOFF_TURNS new spoken lines, one at a time, in the background, never on the reply
    or handoff path, never raises. A failure leaves the last summary (or none) in place."""

    def __init__(self, session, client, ledger=None, background: set | None = None, prior: str = ""):
        self._session, self._client, self._ledger = session, client, ledger
        self._prior = prior
        self._off = False  # call-state fenced the call: no more requests
        self._background = background if background is not None else set()
        self._start, self._done, self._task = 0, 0, None  # first line of this participant; lines the last request covered; request in flight
        self.covered = 0

    def _forgotten(self) -> bool:
        return self._off or bool(getattr(getattr(self._session, "userdata", None), "forgotten", False))

    def _spoken(self) -> list[str]:
        return [f"{'Caller' if m.role == 'user' else 'Agent'}: {m.text_content}" for m in scrub_ctx(self._session.history).messages()
                if m.role in ("user", "assistant") and m.text_content]

    def restart(self) -> None:
        """A new participant took the caller's identity and call-state cleared the summary: earlier speech is never
        summarised again and a request in flight is dropped."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._start = self._done = self.covered = len(self._spoken())
        self._prior = ""

    def turn(self) -> None:
        """Call after each spoken line is added. Synchronous, so two lines cannot start two requests."""
        if self._forgotten() or (self._task is not None and not self._task.done()):
            return
        spoken = self._spoken()
        if len(spoken) - self._start <= HANDOFF_TURNS or len(spoken) - self._done < HANDOFF_TURNS:
            return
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
        prior = mask_display(self._prior) if self._prior else ""
        window = mask_display("\n".join(spoken[self.covered:]))[-(SUMMARY_WINDOW - len(prior)):]
        self._task = asyncio.create_task(self._write(window, len(spoken), prior))
        self._task.add_done_callback(task_failed("call summary"))
        self._background.add(self._task)
        self._task.add_done_callback(self._background.discard)
        return self._task

    async def _write(self, transcript: str, lines_in: int, prior: str = "") -> None:
        try:
            text = await summarise(self._session, transcript, self._client.call_id, self._ledger, SUMMARY_ASK, SUMMARY_TOKENS, prior)
            if text and not self._forgotten():
                await self._client.save_summary(text)
                self._prior, self.covered = text[:SUMMARY_MAX], lines_in
        except Exception as e:
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 409 and _detail(e.response) == "summary off":
                self._off = True
            why = ""  # never the body: a validation 422 echoes the text
            if isinstance(e, httpx.HTTPStatusError):
                code = e.response.headers.get("X-Refused")
                why = f" {e.response.status_code} {code if code in ('blank', 'flagged') else ''}".rstrip()
            log.warning("call %s: summary not updated: %s%s", self._client.call_id, type(e).__name__, why)
