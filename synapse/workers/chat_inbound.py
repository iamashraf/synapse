"""The chat inbound reader: typed caller text from the gateway (already masked) into the live session.

One event at a time, in id order. Each goes through the agent's own on_user_turn_completed first (generate_reply does
not run it): the untrusted-text quoting, and, when a confirmation is open, the code yes/no classifier. A turn the hook
stops (a confirmation answer, an ignored turn) ends there; any other becomes a model reply the way livekit's own text
path does it. Nothing here can act on the bank: only a ConfirmedAction's classified yes does."""
import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

from livekit.agents import StopResponse, llm
from synapse.guard import mask_display, screen

log = logging.getLogger("synapse.workers.chat")
WAIT = 25  # long-poll seconds; the client's timeout must be above it
ITEM_WAIT = 10.0  # how long to wait for the session to record the caller's turn (which queues its transcript line)
STOPPED_WAIT = 2.0


class InboundSource(Protocol):
    async def chat_inbound(self, after: int, wait: int) -> list[dict]: ...
    async def ack_chat(self, upto: int) -> None: ...


class ChatReader:
    """cursor: the last inbound event id whose transcript line is queued (inbound ids are their own id space, not
    transcript seq). A restarted reader starts from the call record's chat_consumed, which handle() acks after
    advancing the cursor (the in-memory cursor still drives the poll)."""

    def __init__(self, source: InboundSource, session, post: Callable[[str, str], bool], cursor: int = 0,
                 item_wait: float = ITEM_WAIT, gate=None, on_ended: Callable[[], Awaitable[None]] | None = None):
        self._source, self._session, self._post, self.cursor, self._item_wait = source, session, post, cursor, item_wait
        self._on_ended = on_ended  # call-state says the call is over (409 ended, 404 gone): the entrypoint ends the job
        self._gate = gate  # the chat verification gate (workers/chat_verify.py), when one runs
        self._kind_of = gate.kind_of if gate is not None else None  # kept after the gate is dropped: a late typed secret is still never a model turn
        self._seen: set[int] = set()  # fed but not confirmed (the item never showed): never fed twice

    async def run(self) -> None:
        while True:
            try:
                events = await self._source.chat_inbound(self.cursor, WAIT)
            except Exception as e:  # the type only; the poll is retried
                if getattr(getattr(e, "response", None), "status_code", None) in (404, 409) and self._on_ended is not None:
                    log.info("chat inbound: the call has ended")
                    return await self._on_ended()
                log.warning("chat inbound poll failed: %s", type(e).__name__)
                await asyncio.sleep(1)
                continue
            for ev in sorted(events, key=lambda e: e["id"]):
                try:
                    await self.handle(ev)
                except Exception as e:  # the type only (never the text): one failed turn (interrupt's RESUME_FAILED) must not end the reader
                    log.warning("chat inbound %s failed: %s", ev["id"], type(e).__name__)
            if events and self.cursor < max(e["id"] for e in events):  # a failed or lost turn holds the cursor: the poll would return it at once
                await asyncio.sleep(1)

    async def handle(self, ev: dict) -> None:
        eid = ev["id"]
        if eid <= self.cursor or eid in self._seen:
            return
        self._seen.add(eid)
        if self._gate is not None and self._gate.stopped:
            self._gate = None  # the chat moved to a call (ChatVerifyGate.stop): from here a typed secret reaches no gate
        if self._gate is None and self._kind_of is not None and self._kind_of(ev):
            log.info("chat inbound %s: a typed secret after the switch to a call is dropped", eid)  # the id only
            return await self._advance(eid)
        if self._gate is not None and self._gate.kind_of(ev):  # a typed ID, date of birth or code: no model message, no history, no turn
            if (r := screen(str(ev.get("raw") or ev["text"]))).flagged:  # screened like any turn; only the class enum is posted, never the text
                await self._gate._client.guard_flag(r.kind, r.reasons)
            await self._gate.take(ev)
            return await self._advance(eid)
        sess = self._session
        # masked here too (call-state already masks what it stores): the hook's StopResponse path posts this text as it is
        msg = llm.ChatMessage(role="user", content=[mask_display(str(ev["text"]), sess.userdata.call_id)])
        # bound to this message's id, not a shared slot: an audio turn committed while the hook awaits stays voice
        self._source.typed_ids.add(msg.id)
        self._source.origin = "chat"  # this turn's agent lines (a fixed line the hook says) are chat, whatever came before
        recorded = asyncio.Event()  # the session recorded this turn: the house listener queues its transcript line

        def on_item(e):
            if e.item.type == "message" and e.item.id == msg.id:
                recorded.set()
        sess.on("conversation_item_added", on_item)
        lost = False
        try:
            stopped = False
            try:  # outside the claim: a confirmation reads user_state, which a claim pins to "speaking"
                await sess.current_agent.on_user_turn_completed(sess.history.copy(), msg)
            except StopResponse:
                stopped = True
            if not stopped:
                async with sess._claim_user_turn():
                    await sess.interrupt()
                    msg.created_at = time.time()  # history orders by created_at: after any turn that came in during the hook
                    sess.generate_reply(user_input=msg)  # the message itself, so the recorded item keeps msg.id
            try:
                await asyncio.wait_for(recorded.wait(), STOPPED_WAIT if stopped else self._item_wait)
            except TimeoutError:
                if not stopped:
                    log.warning("chat inbound %s: turn not recorded; cursor held", eid)
                    lost = True
                    return
                self._post("caller", msg.text_content or "")  # ignored by code, recorded by nobody else
        finally:
            if not lost:  # a lost turn keeps its id: if the session records it late, it is still typed
                self._source.typed_ids.discard(msg.id)
            sess.off("conversation_item_added", on_item)
        await self._advance(eid)

    async def _advance(self, eid: int) -> None:
        self.cursor = eid
        self._seen.discard(eid)
        try:  # after the transcript line is queued; a failed ack only means the next restart re-reads from the older id
            await self._source.ack_chat(eid)
        except Exception as e:  # the type only
            log.warning("chat ack %s failed: %s", eid, type(e).__name__)
