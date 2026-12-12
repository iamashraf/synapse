"""A replacement agent takes over a call whose agent was lost: it starts from call-state's record, never from chat
history, and a checkpoint in memory keeps what was said before the line dropped."""
import asyncio
import logging

import httpx
from livekit.agents import llm

from synapse.guard import mask_output, redact_keypad
from synapse.workers.base import SynapseAgent, resolve
from synapse.workers.flow_steps import Holding
from synapse.workers.handoff import handoff_context
from synapse.workers.human import start_fault_handoff

log = logging.getLogger(__name__)
RESUME_REASON = "the call was cut and a new agent took over"
MARKER = "[line dropped and call resumed]"
MAX_CHECKPOINT = 50_000  # the memory service's limit


async def owns_call(client) -> bool:
    """False when call-state says this worker is not the call's agent: 403 (its token was replaced) or 404 (the call is
    ended or unknown), or the state is ended. Any other failure is not an answer: the call goes on."""
    try:
        return (await client.get_state()).get("state") != "ended"
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (403, 404):
            return False
        log.warning("call %s: could not read the call state: HTTP %s", client.call_id, e.response.status_code)
    except Exception as e:
        log.warning("call %s: could not read the call state: %s", client.call_id, type(e).__name__)
    return True


def _sid_race(e: Exception) -> bool:
    """The record read beat the caller's sid report: call-state's 403 "caller sid required" or 409 "caller not joined"."""
    r = getattr(e, "response", None)
    try:
        return r is not None and (r.status_code, r.json().get("detail")) in {(403, "caller sid required"), (409, "caller not joined")}
    except (ValueError, AttributeError):
        return False


async def fetch_record(client, attempts: int = 3, delay: float = 1.0) -> dict:
    """The call record, retried; raises the last error. A 4xx is an answer, except the sid race, which gets one retry."""
    raced = False
    for i in range(attempts):
        try:
            return await client.get_record()
        except Exception as e:
            race = _sid_race(e)
            if i == attempts - 1 or (isinstance(e, httpx.HTTPStatusError) and 400 <= e.response.status_code < 500 and (not race or raced)):  # a 4xx is an answer
                raise
            raced = raced or race
            log.warning("call %s: record read try %d failed: %s", getattr(client, "call_id", "?"), i + 1, type(e).__name__)
            await asyncio.sleep(delay)


def resumed_agent(record: dict, notes=None, **kw) -> SynapseAgent:
    """The record's active agent, with a note built from the record and no earlier turns."""
    ctx = handoff_context(llm.ChatContext.empty(), record, RESUME_REASON, record["active"], **({"notes": notes} if notes else {}))
    return resolve(record["active"])(chat_ctx=ctx, resumed=True, **kw)


class ResumeFailed(Holding):
    """The record could not be read: the call goes to a person (never ended for it). No model call, no tools."""

    async def on_enter(self) -> None:
        start_fault_handoff(self.session.userdata, self.session)


class Checkpointer:
    """After a turn that left the call record's done or pending list changed, write the masked transcript to memory.
    Never on the reply path; never raises."""

    def __init__(self, client, memory, session, prefix: asyncio.Future | None = None):
        """prefix: a task that gives the text from before the line dropped (full_transcript), for a resumed call."""
        self._client, self._memory, self._session, self._prefix = client, memory, session, prefix
        self._seen: tuple[list[str], list[str]] = ([], [])  # (done, pending) as last written
        self._lock = asyncio.Lock()

    def _forgotten(self) -> bool:
        return getattr(getattr(self._session, "userdata", None), "forgotten", False)

    async def maybe(self) -> None:
        async with self._lock:  # two overlapping turns would write twice, the older text last
            await self._maybe()

    async def _maybe(self) -> None:
        try:
            if self._forgotten():  # a late checkpoint would write deleted data back
                return
            record = await self._client.get_record()
            seen = (list(record["done"]), list(record["pending"]))
            if seen == self._seen:
                return
            before = await asyncio.shield(self._prefix) if self._prefix else ""
            own = "\n".join(f"{m.role}: {m.text_content}" for m in self._session.history.messages() if m.text_content)
            state = "\n".join([*(f"done: {d}" for d in record["done"]), *(f"pending: {p}" for p in record["pending"])])
            text = mask_output(redact_keypad("\n".join(filter(None, (before, own, state)))))
            if self._forgotten():
                return
            await self._memory.checkpoint(text[-MAX_CHECKPOINT:])
            self._seen = seen
        except Exception as e:  # the type only: an exception text can quote the caller
            log.warning("call %s: checkpoint not written: %s", getattr(self._client, "call_id", "?"), type(e).__name__)


async def full_transcript(memory, own_lines: str, resumed: bool) -> str:
    """When resumed: the checkpoint (if memory has one), the marker, then this session's own lines."""
    if not resumed:
        return own_lines
    try:
        before = await memory.get_checkpoint()
    except httpx.HTTPStatusError as e:  # memory keeps checkpoints for verified callers only (403), and 404 when none was written
        level = logging.INFO if e.response.status_code in (403, 404) else logging.WARNING
        log.log(level, "call %s: no checkpoint: HTTP %s", getattr(memory, "call_id", "?"), e.response.status_code)
        before = None
    except Exception as e:
        log.warning("call %s: could not read the checkpoint: %s", getattr(memory, "call_id", "?"), type(e).__name__)
        before = None
    return "\n".join(filter(None, (before, MARKER, own_lines)))
