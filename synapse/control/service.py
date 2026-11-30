"""The observer service: reads masked call-state lines, scores them off the call path, writes only signals.
Call-state masks every line on write (it holds the per-call cue state), so /staff/events is the only source used."""
import asyncio
import logging
import os
from collections import deque

import httpx

from synapse.control.engine import Engine, TurnJob
from synapse.control.observers import Observation, ObserverModel
from synapse.tls.clients import async_transport
from synapse.usage import UsageLedger

log = logging.getLogger("synapse.control.service")
QUEUE_MAX = int(os.environ.get("OBSERVER_QUEUE_MAX", "100"))
SPEND_CAP_USD = float(os.environ.get("OBSERVER_SPEND_CAP_USD", "2"))


class LedgerModel(ObserverModel):
    """Records every model call under role "observer"; past the cap it refuses without calling the model."""

    def __init__(self, *a, ledger: UsageLedger, cap_usd: float = SPEND_CAP_USD, **kw):
        super().__init__(*a, **kw)
        self.ledger, self.cap_usd = ledger, cap_usd

    async def _attempt(self, sdk, model, observer, *a, **kw) -> Observation:
        """Each model call, an escalated one too, is checked against the cap and booked under its own model."""
        try:
            over = self.ledger.cost_usd("observer") >= self.cap_usd
        except KeyError:
            over = True  # an unpriced model is not free
        if over:
            return Observation(observer, error="SpendCap")
        obs = await super()._attempt(sdk, model, observer, *a, **kw)
        u = obs.usage
        self.ledger.record("observer", input=u.input_tokens, cache_read=u.cache_read_tokens,
                           cache_creation=u.cache_creation_tokens, output=u.output_tokens, model=model)
        return obs


class SignalOnly:
    """Read-only toward calls: only a signal with its value (a fixed enum) goes out; no reason text, no intervention, no verdict."""

    def __init__(self, cs):
        self._cs = cs
        self._told: set[tuple[str, str]] = set()  # (call, kind) already logged: one line each, a bounded set

    async def post_signal(self, call_id, turn, name, value, reason="") -> bool:
        return await self._cs.post_signal(call_id, turn, name, value, "")

    async def post_intervention(self, call_id, iv, *a, **kw) -> bool:
        """Dropped by design in this profile, and said so: a decided intervention never vanishes without a line."""
        if (call_id, iv.kind) not in self._told:
            if len(self._told) > 4096:
                self._told.clear()
            self._told.add((call_id, iv.kind))
            log.warning("intervention not sent (signal-only observer): kind=%s call=%s", iv.kind, call_id)
        return False

    async def post_verdict(self, *a, **kw) -> bool:
        return False


class NoTextSink:
    """Scores are kept without any comment text."""

    def __init__(self, out: list | None = None):
        self.out = out if out is not None else []

    def put(self, score) -> None:
        self.out.append(score.__class__(score.name, score.value, score.call_id, score.turn, score.trace_id,
                                        score.observation_id, ""))


class ObserverService:
    def __init__(self, engine: Engine, maxlen: int = QUEUE_MAX):
        self.engine = engine
        self.q: deque[TurnJob | str] = deque(maxlen=maxlen)  # a call id is its end marker; a full deque drops the oldest
        self.dropped = 0
        self._wake = asyncio.Event()

    def submit(self, job: TurnJob) -> None:
        """Never blocks and never raises: the observer must not slow what feeds it."""
        if len(self.q) == self.q.maxlen:
            self.dropped += 1
        self.q.append(job)
        self._wake.set()

    def submit_end(self, call_id: str) -> None:
        """Queued behind the call's turns, so the usage summary is logged after the last one has run."""
        self.q.append(call_id)
        self._wake.set()

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            while self.q:
                x = self.q.popleft()
                if isinstance(x, str):
                    self.engine.end_call(x)
                else:
                    await self.engine.handle(x)  # handle() contains its own failures
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), 0.5)
            except asyncio.TimeoutError:
                pass


def jobs_from_events(items: list[dict]) -> list[TurnJob]:
    """One job per final caller or agent line of /staff/events (already masked by call-state)."""
    out = []
    for e in items:
        d = e.get("data") or {}
        if e.get("kind") != "call.transcript" or not d.get("final", True) or d.get("who") not in ("caller", "agent"):
            continue
        caller = d["who"] == "caller"
        out.append(TurnJob(call_id=e["id"], turn=d.get("seq", 0), caller_text=d["text"] if caller else "", agent="agent",
                           agent_text="" if caller else d["text"], untrusted=[], summary="", final=not caller, carrier={}))
    return out


async def poll(svc: ObserverService, http: httpx.AsyncClient, stop: asyncio.Event, every: float = 1.0) -> None:
    after = None
    while not stop.is_set():
        try:
            r = await http.get("/staff/events", params={"after": after} if after is not None else {})
            r.raise_for_status()
            body = r.json()
            after = body["next"]
            for e in body["items"]:
                if e.get("kind") == "call.ended":
                    svc.submit_end(e["id"])
                for j in jobs_from_events([e]):
                    svc.submit(j)
        except Exception as e:  # quiet: the class only, then try again
            log.warning("feed poll failed: %s", type(e).__name__)
        await asyncio.sleep(every)


def feed_client(url: str, staff_token: str) -> httpx.AsyncClient:
    """The masked-feed reader: the staff token is a header the feed route checks; mutual TLS when TLS_CLIENT_DIR names this service's identity."""
    return httpx.AsyncClient(base_url=url, headers={"X-Staff-Token": staff_token}, timeout=3, transport=async_transport(url))
