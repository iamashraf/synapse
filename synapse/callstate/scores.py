"""The observer's readings as Langfuse scores. Call-state forwards them: it already holds the Langfuse key for its own spans, so the
observer (which writes signals here over its authenticated hop) never needs one.

A score carries ids, the signal's enum value and the reason call-state masked on write; nothing else."""
import asyncio
import hashlib
import logging
import os
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

import httpx

from synapse.providers.secrets import secret_from_env
from synapse.tls.clients import async_transport
from synapse.tracing import exporter_headers, mask_text

log = logging.getLogger("synapse.callstate.scores")

HUMAN_ITEMS = ("verification", "policy", "grounding", "progress", "tone")  # the console scorecard's closed items (reviews_api.ITEMS)
NAMES = {"sentiment": "observer.sentiment", "quality": "observer.quality", "guard": "observer.guard_risk",
         "review": "observer.review.quality", "guard_verdict": "guard.verdict",
         **{f"review_human_{i}": f"review.human.{i}" for i in HUMAN_ITEMS}}  # a person's yes/partly/no per item, categorical
NUMERIC = frozenset({"review"})  # the post-call review's 1 to 5 score; the rest are enum values
SCORES_PATH = "/api/public/scores"
QUEUE_MAX = 500
POLL_S = 0.5
RETRY_PAUSE_S = 1.0


@dataclass(frozen=True)
class Score:
    call_id: str
    turn: int
    name: str  # a signal name (NAMES)
    value: str  # its fixed enum value; a NUMERIC score's number as text
    trace_id: str | None  # call-state's record of the call's trace; None: the score goes on the call's session
    comment: str = ""  # already masked
    metadata: Mapping | None = None  # ids, closed words and numbers only (revision, supersedes, scorer, source)
    key: str = ""  # tells apart readings that share (call, turn, name): a guard verdict's lock and its escalate


class ScoreSink(Protocol):
    def put(self, score: Score) -> None:
        """Never blocks and never raises: a signal route calls it from a threadpool thread."""


class DropSink:
    """Tracing is off: scores go nowhere, and the start log says so."""

    def put(self, score: Score) -> None:
        pass


def langfuse_body(s: Score) -> dict:
    """One POST /api/public/scores body. The id is one per reading (call, turn, name), so a resend overwrites instead of doubling."""
    body: dict = {"id": hashlib.sha256(f"{s.call_id}:{s.turn}:{s.name}{':' + s.key if s.key else ''}".encode()).hexdigest()[:32], "name": NAMES[s.name],
                  "value": float(s.value) if s.name in NUMERIC else s.value,
                  "dataType": "NUMERIC" if s.name in NUMERIC else "CATEGORICAL"}
    if s.trace_id:
        body["traceId"] = s.trace_id
    else:
        body["sessionId"] = s.call_id
    if s.metadata:
        body["metadata"] = dict(s.metadata)
    if s.comment:
        body["comment"] = mask_text(s.comment)
    return body


class LangfuseScoreSink:
    """A bounded queue drained by `run` on the app's loop: a full queue drops the oldest, a failed post is counted and not retried
    (telemetry, like the span exporter). Logs carry a status or an error class, never a body."""

    def __init__(self, http: httpx.AsyncClient, maxlen: int = QUEUE_MAX):
        self.http = http
        self._q: deque[Score] = deque(maxlen=maxlen)  # append and popleft are thread-safe: put runs off the loop
        self.sent = self.failed = self.dropped = 0

    @property
    def pending(self) -> int:
        return len(self._q)

    def put(self, score: Score) -> None:
        if len(self._q) == self._q.maxlen:
            self.dropped += 1
        self._q.append(score)

    async def _send(self, s: Score) -> bool:
        try:
            r = await self.http.post(SCORES_PATH, json=langfuse_body(s))
        except Exception as e:  # any fault, a body that will not build too: one score lost, the drain loop goes on
            log.warning("score post failed: %s name=%s call=%s", type(e).__name__, s.name, s.call_id)
            return False
        if not r.is_success:
            log.warning("score post refused: status=%s name=%s call=%s", r.status_code, s.name, s.call_id)
        return r.is_success

    async def run(self) -> None:
        """Until cancelled. Polls rather than waits on an event: put is called from other threads."""
        while True:
            while self._q:
                if await self._send(self._q.popleft()):
                    self.sent += 1
                else:
                    self.failed += 1
                    await asyncio.sleep(RETRY_PAUSE_S)  # do not hammer a Langfuse that is down
            await asyncio.sleep(POLL_S)

    async def aclose(self) -> None:
        log.info("observer scores: sent=%d failed=%d dropped=%d", self.sent, self.failed, self.dropped)
        await self.http.aclose()


def score_sink(env: Mapping[str, str] = os.environ) -> ScoreSink:
    """The same switch as tracing.make_provider: no host means no scores; a host needs both keys."""
    host = env.get("LANGFUSE_HOST", "")
    if not host:
        log.info("observer scores off: LANGFUSE_HOST unset")
        return DropSink()
    public = env.get("LANGFUSE_PUBLIC_KEY", "")
    secret = (s := secret_from_env("LANGFUSE_SECRET_KEY", env, required=False)) and s.reveal()
    if not public or not secret:
        raise ValueError("LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY must be set")
    headers = {"Authorization": exporter_headers(public, secret)["Authorization"]}
    return LangfuseScoreSink(httpx.AsyncClient(base_url=host.rstrip("/"), headers=headers, timeout=5,
                                               transport=async_transport(host)))
