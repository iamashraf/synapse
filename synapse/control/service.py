"""The observer service: reads masked call-state lines and judges them off the call path.

Each observer (guard, sentiment, quality, and the post-call reviewer) is its own consumer of the same feed: its own queue,
task, timeout, model binding (observer.<name>) and failure count. A slow or failing observer never delays another. Each one
reports, per line, what it did (coverage), so a call's Explain shows which observer saw which line and which did not.
Call-state masks every line on write (it holds the per-call cue state), so /staff/events is the only source used."""
import asyncio
import functools
import logging
import os
import re
from collections import Counter, OrderedDict, deque
from collections.abc import Awaitable, Callable

import httpx

from synapse.control.engine import Engine, TurnJob, env_number
from synapse.control.observers import MAX_TOKENS, Observation, ObserverModel, Usage
from synapse.control.spend import SPEND_CAP, DaySpend
from synapse.tls.clients import async_transport

log = logging.getLogger("synapse.control.service")
_TRACE_ID = re.compile(r"[0-9a-f]{32}")
QUEUE_MAX = env_number("OBSERVER_QUEUE_MAX", 100, int)
LINE_OBSERVERS = ("guard", "sentiment", "quality")
DRAIN_WAIT_S = 30.0
HEARD_MAX = 4096
COVERAGE_EVERY_S = 0.5


class CappedModel(ObserverModel):
    """Every model call is checked against the day's persisted spend first, and booked after; past the cap, or with a
    spend file that cannot be read, it refuses without calling the model."""

    def __init__(self, *a, spend: DaySpend, **kw):
        super().__init__(*a, **kw)
        self.spend = spend

    async def _attempt(self, sdk, model, observer, *a, **kw) -> Observation:
        if why := self.spend.refusal():
            return Observation(observer, error="SpendCap" if why == SPEND_CAP else "CapUnreadable")
        system, user, _schema, _timeout, *rest = a
        held = self.spend.hold(model, (len(system) + len(user)) // 4 + 1, rest[0] if rest else MAX_TOKENS)
        try:
            obs = await super()._attempt(sdk, model, observer, *a, **kw)
            u = obs.usage
            if obs.error == "TimeoutError" and not (u.input_tokens or u.output_tokens):
                # the provider bills a call it was still running: book an estimate (chars/4 in, max_tokens out) so the cap holds
                u = Usage((len(system) + len(user)) // 4 + 1, rest[0] if rest else MAX_TOKENS)
                log.warning("observer call timed out: booked an estimate observer=%s", observer)
            await self.spend.book(model, u)
        finally:
            self.spend.release(held)
        return obs


class Coverage:
    """What each observer did per line, batched per call and posted to call-state. Its own queue: a slow call-state never
    holds an observer. A post that fails is logged and dropped (the line then reads as not reported)."""

    def __init__(self, cs, maxlen: int = 2000):
        self.cs = cs
        self.q: deque[tuple[str, dict]] = deque(maxlen=maxlen)
        self.lost = 0

    def put(self, call_id: str, observer: str, turn: int, status: str) -> None:
        if len(self.q) == self.q.maxlen:
            self.lost += 1
        self.q.append((call_id, {"observer": observer, "turn": turn, "status": status}))

    async def flush(self) -> None:
        by_call: dict[str, list[dict]] = {}
        while self.q:
            cid, item = self.q.popleft()
            by_call.setdefault(cid, []).append(item)
        for cid, items in by_call.items():
            for i in range(0, len(items), 32):
                if not await self.cs.post_coverage(cid, items[i:i + 32]):
                    self.lost += len(items[i:i + 32])
                    log.warning("coverage not posted: lost_total=%d", self.lost)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self.flush()
            await asyncio.sleep(COVERAGE_EVERY_S)


class Lane:
    """One observer's own queue and task. A full queue drops the oldest job and reports that line as dropped."""

    def __init__(self, name: str, work: Callable[[object], Awaitable[str]], coverage: Coverage | None, maxlen: int = QUEUE_MAX):
        self.name, self.work, self.coverage = name, work, coverage
        self.q: deque = deque(maxlen=maxlen)
        self.pending: Counter[str] = Counter()
        self.done: Counter[str] = Counter()
        self._wake = asyncio.Event()

    @staticmethod
    def _call(x) -> str:
        return x if isinstance(x, str) else x.call_id

    def submit(self, x) -> None:
        """Never blocks and never raises: the observer must not slow what feeds it."""
        if len(self.q) == self.q.maxlen:
            old = self.q.popleft()
            self._finish(old, "dropped")
            if self.done["dropped"] in (1, 10, 100) or self.done["dropped"] % 1000 == 0:
                log.warning("observer queue full: oldest dropped observer=%s dropped_total=%d", self.name, self.done["dropped"])
        self.pending[self._call(x)] += 1
        self.q.append(x)
        self._wake.set()

    def _finish(self, x, status: str) -> None:
        self.done[status] += 1
        cid = self._call(x)
        self.pending[cid] -= 1
        if self.pending[cid] <= 0:
            del self.pending[cid]
        if self.coverage is not None and not isinstance(x, str):
            self.coverage.put(x.call_id, self.name, x.turn, status)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            while self.q:
                x = self.q.popleft()
                try:
                    status = await self.work(x)
                except Exception as e:
                    log.warning("observer lane failed: %s observer=%s", type(e).__name__, self.name)
                    status = "error"
                self._finish(x, status)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), 0.5)
            except asyncio.TimeoutError:
                pass


class ObserverService:
    def __init__(self, engine: Engine, maxlen: int = QUEUE_MAX, coverage: Coverage | None = None, drain_wait_s: float = DRAIN_WAIT_S):
        self.engine, self.coverage, self.drain_wait_s = engine, coverage, drain_wait_s
        self.lanes = {n: Lane(n, (lambda job, n=n: engine.observe(n, job)), coverage, maxlen) for n in LINE_OBSERVERS}
        self.reviewer = Lane("reviewer", self._end, None, maxlen)
        self._heard: OrderedDict[str, None] = OrderedDict()  # calls whose caller has spoken, newest last, capped

    def submit(self, job: TurnJob) -> None:
        if job.caller_text:
            self._heard[job.call_id] = None
            if len(self._heard) > HEARD_MAX:
                self._heard.popitem(last=False)
        # an agent line before the caller spoke is the greeting: it answers nothing, so quality does not judge it
        # a line code speaks (workers/lines.py) is not the model's answer: quality does not judge it
        names = (["guard", "sentiment"] if job.caller_text else []) + (
            ["quality"] if job.agent_text and job.call_id in self._heard and not _is_fixed(job.agent_text) else [])
        for n in names:
            if n == "guard" and not self.engine.guard:
                if self.coverage is not None:
                    self.coverage.put(job.call_id, "guard", job.turn, "off")
                continue
            self.lanes[n].submit(job)

    def submit_end(self, call_id: str, carrier: dict[str, str] | None = None) -> None:
        self.reviewer.submit(TurnJob(call_id, 0, "", "", "", [], "", True, carrier or {}))

    async def _end(self, job: TurnJob) -> str:
        """After the hang-up: wait (bounded) for the line observers to finish the call, review it, then log its cost once."""
        call_id, waited = job.call_id, 0.0
        while any(lane.pending.get(call_id) for lane in self.lanes.values()) and waited < self.drain_wait_s:
            await asyncio.sleep(0.2)
            waited += 0.2
        status = await self.engine.review(call_id, job.carrier)
        self.engine.end_call(call_id)
        return status

    async def run(self, stop: asyncio.Event) -> None:
        tasks = [lane.run(stop) for lane in (*self.lanes.values(), self.reviewer)]
        await asyncio.gather(*tasks, *([self.coverage.run(stop)] if self.coverage is not None else []))


@functools.cache
def _fixed() -> frozenset[str]:
    from synapse.workers.lines import fixed_lines  # lazy: the workers module is heavy and only needed to compare
    return frozenset(fixed_lines())


def _is_fixed(text: str) -> bool:
    return text.strip() in _fixed()


def carrier_of(event: dict) -> dict[str, str]:
    """A parent under the call's own trace (the feed has its trace id, not its span id: a random one stands in, as
    synapse.tracing does for a call's stored trace), so observer spans land in the call's trace. No valid id: {}."""
    t = event.get("trace_id")
    if not (isinstance(t, str) and _TRACE_ID.fullmatch(t) and int(t, 16)):
        return {}
    return {"traceparent": f"00-{t}-{int.from_bytes(os.urandom(8), 'big') or 1:016x}-01"}


def jobs_from_events(items: list[dict]) -> list[TurnJob]:
    """One job per final caller or agent line of /staff/events (already masked by call-state). The feed names no agent."""
    out = []
    for e in items:
        d = e.get("data") or {}
        if e.get("kind") != "call.transcript" or not d.get("final", True) or d.get("who") not in ("caller", "agent"):
            continue
        if d["who"] == "agent" and d.get("truncated"):
            continue
        caller = d["who"] == "caller"
        out.append(TurnJob(call_id=e["id"], turn=d.get("seq", 0), caller_text=d["text"] if caller else "", agent="",
                           agent_text="" if caller else d["text"],
                           untrusted=[f"{t['name']}: {t['result']}" for t in d.get("tools") or []], summary="", final=not caller, carrier=carrier_of(e),
                           public=[v for t in d.get("tools") or [] for v in t.get("public") or [] if isinstance(v, str)]))
    return out


FEED_WAIT_S = 10  # call-state's feed MAX_WAIT: a quiet poll parks this long on the server


async def poll(svc: ObserverService, http: httpx.AsyncClient, stop: asyncio.Event, every: float = 1.0) -> None:
    after, gaps = None, 0
    while not stop.is_set():
        try:
            r = await http.get("/staff/events", params={"after": after, "wait": FEED_WAIT_S} if after is not None else {})
            r.raise_for_status()
            body = r.json()
            if body.get("gap"):
                gaps += 1
                log.warning("feed gap: lines were trimmed before the observers read them gaps_total=%d", gaps)
            after = body["next"]
            for e in body["items"]:
                try:  # `after` has moved on: one bad event must not drop the ones behind it
                    for j in jobs_from_events([e]):
                        svc.submit(j)
                    if e.get("kind") == "call.ended":
                        svc.submit_end(e["id"], carrier_of(e))
                except Exception as err:
                    log.warning("feed event skipped: %s", type(err).__name__)
        except Exception as e:
            log.warning("feed poll failed: %s", type(e).__name__)
        await asyncio.sleep(every)


def feed_client(url: str, staff_token: str) -> httpx.AsyncClient:
    """The masked-feed reader: the staff token is a header the feed route checks; mutual TLS when TLS_CLIENT_DIR names this service's identity."""
    return httpx.AsyncClient(base_url=url, headers={"X-Staff-Token": staff_token}, timeout=FEED_WAIT_S + 5, transport=async_transport(url))
