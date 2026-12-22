"""The provider layer behind POST /search: a primary grounding provider, and the built-in RAG as the fallback while we migrate.

Policy: a primary's none is final (no retry, no fallthrough). Only Unavailable moves on, to the fallback if there is one, else
it reaches the caller as "search unavailable", which the worker says as its search-down line, not as a refusal. Unavailable is never cached."""
import asyncio
import logging
import os
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date

from starlette.concurrency import run_in_threadpool

from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.mapping import TIER_LABELS, Unavailable
from synapse.knowledge.idtokens import normal
from synapse.knowledge.search import SearchResult
from synapse.knowledge.settings import RetrievalSettings
from synapse.providers.secrets import read_secret_file

log = logging.getLogger("synapse.knowledge.ground")
SEARCH_BUDGET_S = 2.3   # the worker's 2.5 s knowledge timeout (workers/knowledge.py TIMEOUT) less the reply's own hop
FALLBACK_RESERVE_S = 0.4   # kept back from the primary so a primary that times out still leaves the built-in search its turn
BREAKER_THRESHOLD, BREAKER_COOLDOWN_S = 3, 10.0
CAPS_BUDGET_S, CAPS_RETRY_S = 2.0, 30.0
CACHE_TTL_S, CACHE_MAX = 60.0, 256   # shortcut: in memory per process, oldest dropped first; a shared store with more than one replica


@dataclass(frozen=True)
class Served:
    """The answer, who gave it ("provider", "cache" or "builtin") and, for the built-in, the code the provider failed with: fixed codes, for the log."""
    result: SearchResult
    by: str
    primary_error: str = "-"


@dataclass(frozen=True)
class Ask:
    """One search as the service sees it, after the call-state check."""
    query: str
    tier: str
    tag: str | tuple[str, ...] | None
    scope: str
    cfg: RetrievalSettings
    as_of: date | None = None


class Breaker:
    """Opens after BREAKER_THRESHOLD consecutive failures, or at once for a 429 with Retry-After (trip). After the cooldown one probe
    goes through; a probe that never reports back (the worker cancelled it) frees the next one a cooldown later."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.failures, self.open_until, self.probe_until = clock, 0, 0.0, 0.0

    def allow(self) -> bool:
        if self.failures < BREAKER_THRESHOLD:
            return True
        if (now := self.clock()) < max(self.open_until, self.probe_until):
            return False
        self.probe_until = now + BREAKER_COOLDOWN_S
        return True

    def success(self) -> None:
        self.failures, self.probe_until = 0, 0.0

    def failure(self) -> None:
        self.failures, self.probe_until = self.failures + 1, 0.0
        if self.failures >= BREAKER_THRESHOLD:
            self.open_until = self.clock() + BREAKER_COOLDOWN_S

    def trip(self, seconds: float) -> None:
        self.failures, self.probe_until, self.open_until = BREAKER_THRESHOLD, 0.0, self.clock() + seconds


class RemoteProvider:
    """A provider over HTTP. Nothing contacts it at construction: one that is down at start leaves the service degraded, not stopped."""

    def __init__(self, name: str, client: GroundClient, clock=time.monotonic):
        self.name, self.client, self.clock = name, client, clock
        self.index_version: str | None = None   # the last one the provider reported: a change of content changes the cache key
        self.caps: dict | None = None
        self.breaker = Breaker(clock)
        self._caps_try = -CAPS_RETRY_S
        self._caps_task: asyncio.Task | None = None

    async def refresh_caps(self) -> None:
        """Best effort, off the call path. Never raises."""
        self._caps_try = self.clock()
        try:
            self.caps = await self.client.capabilities(CAPS_BUDGET_S)
        except Unavailable as e:
            log.warning("ground provider=%s capabilities unavailable code=%s", self.name, e.reason)

    def _kick_caps(self) -> None:
        if self.caps is None and self.clock() - self._caps_try >= CAPS_RETRY_S and not (self._caps_task and not self._caps_task.done()):
            self._caps_task = asyncio.create_task(self.refresh_caps())

    def _tags(self, tag) -> list[str]:
        """Only the tags the provider declares: a provider may refuse a tag it does not know. Unknown capabilities: none sent."""
        declared = (self.caps or {}).get("tags")
        wanted = (tag,) if isinstance(tag, str) else tag or ()
        return [t for t in wanted if isinstance(declared, list) and t in declared]

    async def search(self, ask: Ask, deadline_s: float) -> tuple[SearchResult, bool]:
        """(result, cacheable). Raises Unavailable."""
        self._kick_caps()
        if self.caps is not None and (self.caps.get("provenance") != "quotable" or not str(self.caps.get("contract", "")).startswith("0.")):
            raise Unavailable("unsupported")   # an ungrounded provider may only be a shadow; another contract major is not ours to read
        if deadline_s < 0.05:
            raise Unavailable("deadline")
        if not self.breaker.allow():
            raise Unavailable("breaker_open")
        try:
            got = await self.client.ground(ask.query, ask.tier, deadline_s, top_k=ask.cfg.top_k, tags=self._tags(ask.tag), as_of=ask.as_of)
        except Unavailable as e:
            self.breaker.trip(e.retry_after_s) if e.retry_after_s else self.breaker.failure()   # a 429's Retry-After keeps the primary skipped until it passes
            raise
        self.breaker.success()
        self.index_version = got.index_version
        return got.result, got.cacheable


class BuiltinProvider:
    """Provider zero: the built-in index behind the same interface. Its search is CPU work, so it runs in a thread."""

    def __init__(self, search: Callable[[Ask], SearchResult]):
        self._search = search

    async def search(self, ask: Ask) -> SearchResult:
        return await run_in_threadpool(self._search, ask)


class GroundRouter:
    def __init__(self, primary: RemoteProvider, fallback: BuiltinProvider | None, clock=time.monotonic):
        self.primary, self.fallback, self.clock = primary, fallback, clock
        self._cache: OrderedDict[tuple, tuple[float, SearchResult]] = OrderedDict()

    def _key(self, ask: Ask) -> tuple:
        """Provider, its index version, the labels the tier maps to, the edition asked for and the question. The topic tags and
        top_k are in it too: they change what the provider returns."""
        tags = (ask.tag,) if isinstance(ask.tag, str) else tuple(sorted(ask.tag or ()))
        return (self.primary.name, self.primary.index_version, TIER_LABELS[ask.tier], ask.as_of, tags, ask.cfg.top_k,
                normal(ask.query).casefold())

    async def search(self, ask: Ask, remaining_s: float) -> Served:
        """remaining_s: what is left of SEARCH_BUDGET_S after the call-state check. Raises Unavailable when nothing answered."""
        key, now = self._key(ask), self.clock()
        if (hit := self._cache.get(key)) and now - hit[0] < CACHE_TTL_S:
            return Served(hit[1], "cache")
        reserve = FALLBACK_RESERVE_S if self.fallback else 0.0
        try:
            result, cacheable = await self.primary.search(ask, remaining_s - reserve)
        except Unavailable as e:
            log.warning("ground provider=%s unavailable code=%s fallback=%s", self.primary.name, e.reason, self.fallback is not None)
            if self.fallback is None:
                raise
            return Served(await self.fallback.search(ask), "builtin", e.reason)
        if cacheable:   # found and none only; the fallback's answers and every Unavailable stay out
            key = self._key(ask)   # again: the answer may have told us a new index version
            self._cache[key] = (now, result)
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_MAX:
                self._cache.popitem(last=False)
        return Served(result, "provider")


def from_env(builtin: Callable[[Ask], SearchResult], env: Mapping[str, str] = os.environ) -> GroundRouter | None:
    """KNOWLEDGE_GROUND_URL is the flag: unset, the service behaves as before. The bearer is read from a file, never from the environment."""
    if not (url := env.get("KNOWLEDGE_GROUND_URL")):
        return None
    if not (path := env.get("KNOWLEDGE_GROUND_TOKEN_FILE")):
        raise ValueError("KNOWLEDGE_GROUND_URL needs KNOWLEDGE_GROUND_TOKEN_FILE")
    fallback = env.get("KNOWLEDGE_GROUND_FALLBACK", "builtin")   # builtin while the built-in RAG is still the safety net
    if fallback not in ("builtin", "none"):
        raise ValueError("KNOWLEDGE_GROUND_FALLBACK must be builtin or none")
    token = read_secret_file(path, entry="knowledge-ground-token").reveal()
    return GroundRouter(RemoteProvider("ground", GroundClient(url, token)), BuiltinProvider(builtin) if fallback == "builtin" else None)
