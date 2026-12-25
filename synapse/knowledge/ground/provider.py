"""One grounding provider as the router uses it: its capabilities, its breaker and one search, with the rules for a provider that does not judge."""
import asyncio
import contextvars
import logging
import math
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import date

from synapse.knowledge.ground import telemetry
from synapse.knowledge.ground.breaker import Breaker
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import BREAKER_COOLDOWN_S, BREAKER_THRESHOLD, EVIDENCE_CHARS
from synapse.knowledge.ground.ingest_client import IngestClient
from synapse.knowledge.ground.mapping import PREFIX, Unavailable
from synapse.knowledge.pastrange import PastRange
from synapse.knowledge.result import SearchResult
from synapse.knowledge.settings import RetrievalSettings

log = logging.getLogger("synapse.knowledge.ground")
CAPS_BUDGET_S, CAPS_RETRY_S = 1.0, 10.0
SHED_FLOOR_S = 1.0   # how long a shed 503 with no usable Retry-After parks its provider (S11 says it sends one: this guards the one that does not)
CAPS_REFRESH_S = 5.0   # how stale the provider's index version may be: a changed version changes the cache key, so a withdrawn document leaves within this
CALLER_LEFT: contextvars.ContextVar[list | None] = contextvars.ContextVar("caller_left", default=None)   # a request's mark: non-empty once its caller left before its own timeout
BUSY = ("overloaded", "busy")   # the replies that defer, not fail: nothing was started
BUSY_WAIT_CAP_S = 5.0   # a park longer than this is never waited for: the caller fails at once and its route moves on
BUSY_RETRY_MIN_S = 1.5   # what must be left after a wait for the retry to be worth sending (the worker's MIN_SEARCH_S)
BUSY_WAITERS = 2   # callers that may wait on one park at once: more fail at once, so its end is no stampede
NONE_UNJUDGED, LOW_UNJUDGED = "none_unjudged", "low_unjudged"   # the Unavailable codes of a provider that does not judge


@dataclass(frozen=True)
class Ask:
    """One search as the service sees it, after the call-state check."""
    query: str
    tier: str
    tag: str | tuple[str, ...] | None
    scope: str
    cfg: RetrievalSettings
    agent: str = ""   # the agent call state names, never a header: it becomes a label, so it is access
    as_of: date | None = None   # a past-period question (contract v0.4 E9): the editions in force on this UTC date
    include_superseded: bool = False   # a past-period question without a date (E11): current and old editions, newest first
    window: PastRange | None = None   # the period that question names (E21): the host keeps the editions in force in it, whatever the provider sent
    speculative: bool = False   # a search begun before the turn needs it: refused as busy rather than queued behind a taken slot


class RemoteProvider:
    """A provider over HTTP. Nothing contacts it at construction: one that is down at start leaves the service degraded, not stopped.
    Its capabilities decide whether it may be used at all, so none of its evidence is accepted before they have loaded."""

    def __init__(self, name: str, client: GroundClient, clock=time.monotonic, *, timeout_s: float | None = None, max_query_chars: int = 300,
                 ingest: IngestClient | None = None, judges: bool = False, breaker_threshold: int = BREAKER_THRESHOLD,
                 breaker_cooldown_s: float = BREAKER_COOLDOWN_S, evidence_chars: int = EVIDENCE_CHARS, requires: tuple[str, ...] = (), store: str | None = None,
                 busy_wait: bool = True):
        self.name, self.client, self.clock, self.ingest = name, client, clock, ingest   # ingest: the write client, None for a provider that is read-only here
        self.requires = tuple(requires)   # supports flags that must be true for its evidence to be used
        self.store = store or name   # the entry that owns its documents: the sync engine writes only through that one
        if self.store != name and ingest is not None:
            raise ValueError("an entry on another entry's store has no write client")
        self.timeout_s = timeout_s   # the router caps this provider's deadline at it
        self.max_query_chars = max_query_chars   # used only when the capabilities declare no limit of their own
        self.index_version: str | None = None   # the last one the provider reported: a change of content changes the cache key
        self.caps: dict | None = None
        self.caps_ok = False   # whether the last capabilities fetch succeeded: the providers view reads kept capabilities as unknown, never as met
        self.caps_ok_at = float("-inf")   # when it last succeeded: an ingest format is never offered on an older success than CAPS_REFRESH_S
        self.judges = judges   # whether its none may be trusted as final; false: a score gate only (search sets its none and its low-confidence found aside)
        self.breaker = Breaker(clock, threshold=breaker_threshold, cooldown_s=breaker_cooldown_s)
        self.write_breaker = Breaker(clock)   # the write path's own: a refused document or a failed write never opens the read breaker
        self.evidence_chars = evidence_chars   # the evidence budget, sent only to a provider that sizes its evidence
        self.shed_reason = "overloaded"   # the code that parked it ("busy" for a 429), so the skip inside Retry-After reads the same in logs
        self.shed_until = 0.0   # a 503 overloaded's Retry-After: until then a call fails at once unless it can wait the park out (search), and the breaker never hears of it
        self.busy_wait, self.sleep, self._waiters = busy_wait, asyncio.sleep, 0   # whether a caller may wait out a short park inside its deadline
        self._caps_try = float("-inf")
        self._refresh: asyncio.Task | None = None
        self._slots: tuple[asyncio.AbstractEventLoop, int, asyncio.Semaphore] | None = None   # in-flight /ground requests, at most the provider's declared max_concurrency

    async def refresh_caps(self, budget_s: float = CAPS_BUDGET_S) -> None:
        """Keeps the old capabilities when a refresh fails. Never raises."""
        self._caps_try = self.clock()
        try:
            self.caps = await self.client.capabilities(budget_s)
            self.caps_ok, self.caps_ok_at = True, self.clock()
            if isinstance(version := self.caps.get("index_version"), str) and version:
                self.index_version = version
        except Unavailable as e:
            self.caps_ok = False
            (log.error if e.reason.startswith("config_") else log.warning)("ground provider=%s capabilities unavailable code=%s", self.name, e.reason)
        except Exception as e:   # a bug or an odd error: the old capabilities stay, and the type is logged, never its text
            self.caps_ok = False
            log.error("ground provider=%s capabilities unavailable code=error type=%s", self.name, type(e).__name__)

    def takes_documents(self) -> bool | None:
        """True when a write client is configured and the capabilities declare supports.ingest; None until the capabilities have loaded."""
        if self.ingest is None:
            return False
        if self.caps is None:
            return None
        supports = self.caps.get("supports")
        return isinstance(supports, dict) and supports.get("ingest") is True

    def retains(self) -> bool:
        """True when the capabilities declare supports.supersedes_mode = retain and include_superseded (contract v0.4 E1, E2): an edition's PUT may keep what it replaces."""
        supports = (self.caps or {}).get("supports")
        return isinstance(supports, dict) and supports.get("supersedes_mode") == "retain" and supports.get("include_superseded") is True

    def budget_sized(self) -> bool:
        """True when the capabilities declare supports.evidence_budget (contract v0.5): it sizes its evidence to max_evidence_chars."""
        supports = (self.caps or {}).get("supports")
        return isinstance(supports, dict) and supports.get("evidence_budget") is True

    def sent_budget(self) -> int | None:
        """The max_evidence_chars a search sends now, None when none is sent."""
        return self.evidence_chars if self.budget_sized() else None

    async def refresh_due(self) -> None:
        """The providers view's refresh: one flight shared with kick_refresh, never sooner than the search path would ask (CAPS_RETRY_S while
        nothing has loaded), shielded so a caller that leaves does not stop it."""
        if not (self._refresh and not self._refresh.done()):
            if self.clock() - self._caps_try < (CAPS_RETRY_S if self.caps is None else CAPS_REFRESH_S):
                return
            self._refresh = asyncio.create_task(self.refresh_caps())
        await asyncio.shield(self._refresh)

    def fresh(self) -> bool:
        """The last capabilities fetch succeeded, at most CAPS_REFRESH_S ago."""
        return self.caps_ok and self.clock() - self.caps_ok_at <= CAPS_REFRESH_S

    def flag(self, f: str) -> str:
        """met, unmet or unknown: unknown unless the last capabilities fetch succeeded, so a provider that went away never reads met."""
        if not self.caps_ok:
            return "unknown"
        supports = self.caps.get("supports")
        return "met" if isinstance(supports, dict) and supports.get(f) is True else "unmet"

    def health(self) -> str:
        """For the providers view: unreachable (the last capabilities fetch failed), unusable (loaded, but not ours to use) or ok."""
        return "unreachable" if not self.caps_ok else "ok" if self.usable() else "unusable"

    def usable(self) -> bool:
        """Whether its capabilities have loaded and allow its evidence to be used."""
        try:
            self._prefix()
        except Unavailable:
            return False
        return True

    def _prefix(self) -> str:
        """The namespace of the provider's evidence ids: its declared name. Raises Unavailable when it may not be used at all."""
        caps = self.caps or {}
        name = (caps.get("provider") or {}).get("name") if isinstance(caps.get("provider"), dict) else None
        if caps.get("provenance") != "quotable" or not str(caps.get("contract", "")).startswith("0.") or not (isinstance(name, str) and PREFIX.fullmatch(name)):
            raise Unavailable("unsupported")   # an ungrounded provider may only be a shadow; another contract major is not ours to read
        supports = caps.get("supports") if isinstance(caps.get("supports"), dict) else {}
        if any(supports.get(f) is not True for f in self.requires):
            raise Unavailable("unsupported_flag")
        return name

    async def _ensure_caps(self, deadline_s: float) -> None:
        if self.caps is None:
            if self.clock() - self._caps_try < CAPS_RETRY_S:
                raise Unavailable("caps_unknown")
            await asyncio.shield(self.refresh_caps(min(CAPS_BUDGET_S, deadline_s / 2)))   # a caller that leaves does not leave the capabilities unloaded for CAPS_RETRY_S
            if self.caps is None:
                self.breaker.failure()
                raise Unavailable("caps_unknown")
        else:
            self.kick_refresh()

    def caps_due(self) -> bool:
        return self.caps is None or self.clock() - self._caps_try >= CAPS_REFRESH_S

    def kick_refresh(self) -> None:
        """Off the call path: a provider that turned ungrounded, or moved to a new index version, is seen by the next call."""
        if self.caps is not None and self.clock() - self._caps_try >= CAPS_REFRESH_S and not (self._refresh and not self._refresh.done()):
            self._refresh = asyncio.create_task(self.refresh_caps())

    def sent_tags(self, tag) -> list[str]:
        """Only the tags the provider declares: a provider may refuse a tag it does not know."""
        declared = (self.caps or {}).get("tags")
        wanted = (tag,) if isinstance(tag, str) else tag or ()
        return [t for t in wanted if isinstance(declared, list) and t in declared]

    async def search(self, ask: Ask, deadline_s: float, waits: list[float] | None = None) -> tuple[SearchResult, bool]:
        """(result, cacheable). Raises Unavailable. waits: None never waits (the router passes None when the route has a fallback to go to instead);
        a list lets a busy provider whose park ends inside the deadline be waited for once and asked again, and gets the seconds waited."""
        end = self.clock() + deadline_s
        try:
            return await self._search(ask, deadline_s)
        except Unavailable as e:
            if waits is None or ask.speculative or e.reason not in BUSY or (park := self._park(end - self.clock())) is None:
                raise
            reason = e.reason
        outcome, began = "cancelled", self.clock()
        try:
            self._waiters += 1
            try:
                await self.sleep(park)
            finally:
                self._waiters -= 1
            waits.append(self.clock() - began)
            got = await self._search(ask, end - self.clock())   # its own busy fails: one wait per request
            outcome = "ok"
            return got
        except Unavailable as e:
            outcome = e.reason
            raise
        finally:
            log.info("ground provider=%s busy_wait reason=%s wait_ms=%d outcome=%s", self.name, reason, round((self.clock() - began) * 1000) if outcome == "cancelled" else round(sum(waits) * 1000), outcome)
            telemetry.busy_wait(self.name, reason, outcome)

    def _park(self, left_s: float) -> float | None:
        """The seconds to wait when the park is short, fits the deadline with time to spare and a waiter's place is free; None (no wait) otherwise."""
        park = self.shed_until - self.clock()
        ok = self.busy_wait and 0 < park <= BUSY_WAIT_CAP_S and park + BUSY_RETRY_MIN_S <= left_s and self._waiters < BUSY_WAITERS
        return park if ok else None

    async def _search(self, ask: Ask, deadline_s: float) -> tuple[SearchResult, bool]:
        if deadline_s < 0.05:
            raise Unavailable("no_time")
        if self.breaker.blocked():
            raise Unavailable("breaker_open")
        if self.clock() < self.shed_until:
            raise Unavailable(self.shed_reason)
        start = self.clock()
        await self._ensure_caps(deadline_s)
        prefix = self._prefix()
        limit = (self.caps.get("limits") or {}).get("max_query_chars") if isinstance(self.caps.get("limits"), dict) else None
        if len(ask.query) > (limit if type(limit) is int else self.max_query_chars):
            raise Unavailable("query_too_long")   # never truncated: a shortened question is another question
        if (deadline_s := deadline_s - (self.clock() - start)) < 0.05:
            raise Unavailable("no_time")
        async with self._slot(deadline_s, ask.speculative) as deadline_s:   # a request never has more in flight to one provider than it accepts
            return await self._ask(ask, deadline_s, prefix)

    def _semaphore(self) -> asyncio.Semaphore:
        """Sized from limits.max_concurrency (an int of 1 or more, else 1: a provider whose limits are unknown, or not loaded yet, is held to one request at a time, by design; search() loads them first). One per running loop; a changed limit starts a new one, so requests already in flight finish under the old."""
        limits = (self.caps or {}).get("limits")
        n = limits.get("max_concurrency") if isinstance(limits, dict) else None
        n, loop = n if type(n) is int and n >= 1 else 1, asyncio.get_running_loop()
        if self._slots is None or self._slots[:2] != (loop, n):
            self._slots = loop, n, asyncio.Semaphore(n)
        return self._slots[2]

    @asynccontextmanager
    async def _slot(self, deadline_s: float, speculative: bool = False):
        """Yields the deadline left after the wait for a free slot: the wait counts against it. A speculative ask never waits: busy at once, breaker and shed untouched."""
        start, sem = self.clock(), self._semaphore()
        if speculative and sem.locked():
            raise Unavailable("busy")
        try:
            async with asyncio.timeout(deadline_s):
                await sem.acquire()
        except TimeoutError:
            raise Unavailable("no_time") from None
        try:
            if (left := deadline_s - (self.clock() - start)) < 0.05:
                raise Unavailable("no_time")
            yield left
        finally:
            sem.release()

    async def _ask(self, ask: Ask, deadline_s: float, prefix: str) -> tuple[SearchResult, bool]:
        supports = self.caps.get("supports")
        supports = supports if isinstance(supports, dict) else {}
        probe = self.breaker.failures >= self.breaker.threshold   # allowed while the threshold is met: this ask is the probe
        if not self.breaker.allow():
            raise Unavailable("breaker_open")
        keeps = supports.get("include_superseded") is True   # a provider that keeps history is asked for it, never for a date: as_of would hide an unchanged document dated at upload (E21)
        as_of = ask.as_of if ask.as_of is not None and not keeps and supports.get("as_of") is True else None
        past = (ask.include_superseded or ask.as_of is not None) and as_of is None   # a date the provider does not take is asked as a range (E21), never both (E11)
        budget = {"max_evidence_chars": b} if (b := self.sent_budget()) is not None else {}
        limits = self.caps.get("limits")
        cap = limits.get("max_deadline_ms") if isinstance(limits, dict) else None
        if type(cap) is int and cap >= 1:   # read from the live capabilities, never a constant; a junk value is no limit
            budget["max_deadline_ms"] = cap
        try:
            got = await self.client.ground(ask.query, ask.tier, ask.agent, deadline_s, top_k=ask.cfg.top_k, tags=self.sent_tags(ask.tag), as_of=as_of, prefix=prefix,
                                           include_superseded=past and keeps, **budget)
        except Unavailable as e:
            if e.reason in BUSY:   # deferred, not failed (S11; a 429 busy is the same for a provider at its max_concurrency): skip for Retry-After, no failure, no trip
                self.shed_reason = e.reason
                hint = e.retry_after_s if math.isfinite(e.retry_after_s) and e.retry_after_s > 0 else SHED_FLOOR_S
                self.shed_until = self.clock() + hint   # a provider that sends no usable Retry-After is still given a short rest, not asked again at once
                self.breaker.neutral()
                raise
            if e.reason == "deadline":   # the provider declined at its own budget and answered: not a hung provider, so no failure and no rest (a client timeout is "timeout" and counts)
                self.breaker.neutral()
                raise
            if e.retry_after_s:
                self.breaker.trip(e.retry_after_s)   # a 429's Retry-After keeps the primary skipped until it passes
            else:
                self.breaker.failure()
            raise
        except asyncio.CancelledError:   # a caller that left says nothing of the provider: its probe is free again; any other cancel (a worker's timeout) keeps the cooldown
            if probe and CALLER_LEFT.get():
                self.breaker.neutral()
            raise
        except Exception as e:   # anything else is an outage too: the breaker counts it and the next provider is asked
            self.breaker.failure()
            log.error("ground provider=%s search raised type=%s", self.name, type(e).__name__)
            raise Unavailable("error") from None
        self.breaker.success()
        self.index_version = got.index_version
        if ask.as_of is not None and got.result.passages:
            got = replace(got, result=_in_force(got.result, ask.as_of, self.name))   # a provider that cannot date its editions is checked here, one that can is not trusted blindly (E16)
        if not self.judges:   # it answered well, but its none or its thin found proves nothing about the documents: the route's fallback decides
            if got.result.status != "ok":
                raise Unavailable(NONE_UNJUDGED)
            if got.low or not got.confident:   # silence is not confidence: a reply without an explicit low_confidence = false is low
                raise Unavailable(LOW_UNJUDGED)
        return got.result, got.cacheable


def _in_force(result: SearchResult, day: date, name: str) -> SearchResult:
    """The editions in force on `day` (E9: effective_date <= day < valid_until), judged within each lineage of the reply (E21): an old edition with no valid_until
    is never in force on a date, and a document with no lineage in the reply is kept as it is. Nothing left is Unavailable: the provider returned no edition
    that answers that date, which says nothing about the documents."""
    iso = day.isoformat()
    linked = {p.doc_id for p, _ in result.passages if p.superseded_by} | {p.superseded_by for p, _ in result.passages if p.superseded_by}
    kept = [(p, s) for p, s in result.passages if p.doc_id not in linked or (p.effective_date <= iso and (p.valid_until is None and not p.superseded_by or p.valid_until is not None and iso < p.valid_until))]
    if len(kept) < len(result.passages):
        log.info("ground provider=%s dropped %d evidence items outside the asked date", name, len(result.passages) - len(kept))
    if not kept:
        raise Unavailable("out_of_range")
    return SearchResult(result.status, result.gate_score, kept)
