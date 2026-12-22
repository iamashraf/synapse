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

from synapse.knowledge.ground.client import GRACE_S, GroundClient
from synapse.knowledge.ground.mapping import PREFIX, Unavailable, labels_for
from synapse.knowledge.idtokens import normal
from synapse.knowledge.search import SearchResult
from synapse.knowledge.settings import RetrievalSettings
from synapse.knowledge.timeout import knowledge_timeout_s
from synapse.providers.secrets import read_secret_file

log = logging.getLogger("synapse.knowledge.ground")
SEARCH_BUDGET_S = knowledge_timeout_s() - 0.2   # the worker's knowledge timeout (workers/knowledge.py TIMEOUT) less the reply's own hop
FALLBACK_RESERVE_S = 0.4   # kept back from the primary (its grace included) so a primary that times out still leaves the built-in search its turn
MIN_FALLBACK_S = 0.1
BREAKER_THRESHOLD, BREAKER_COOLDOWN_S = 3, 10.0
CAPS_BUDGET_S, CAPS_RETRY_S = 1.0, 10.0
CAPS_REFRESH_S = 5.0   # how stale the provider's index version may be: a changed version changes the cache key, so a withdrawn document leaves within this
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
    agent: str = ""   # the agent call state names, never a header: it becomes a label, so it is access
    as_of: date | None = None   # shortcut: /search carries no as_of yet, so this is always None; it is in the cache key already for when it does


class Breaker:
    """Opens after BREAKER_THRESHOLD consecutive failures, or at once for a 429 with Retry-After (trip). After the cooldown one probe
    goes through; a probe that never reports back (the worker cancelled it) frees the next one a cooldown later."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.failures, self.open_until, self.probe_until = clock, 0, 0.0, 0.0

    def blocked(self) -> bool:
        return self.failures >= BREAKER_THRESHOLD and self.clock() < max(self.open_until, self.probe_until)

    def allow(self) -> bool:
        if self.blocked():
            return False
        if self.failures >= BREAKER_THRESHOLD:
            self.probe_until = self.clock() + BREAKER_COOLDOWN_S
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
    """A provider over HTTP. Nothing contacts it at construction: one that is down at start leaves the service degraded, not stopped.
    Its capabilities decide whether it may be used at all, so none of its evidence is accepted before they have loaded."""

    def __init__(self, name: str, client: GroundClient, clock=time.monotonic):
        self.name, self.client, self.clock = name, client, clock
        self.index_version: str | None = None   # the last one the provider reported: a change of content changes the cache key
        self.caps: dict | None = None
        self.breaker = Breaker(clock)
        self._caps_try = float("-inf")
        self._refresh: asyncio.Task | None = None

    async def refresh_caps(self, budget_s: float = CAPS_BUDGET_S) -> None:
        """Keeps the old capabilities when a refresh fails. Never raises."""
        self._caps_try = self.clock()
        try:
            self.caps = await self.client.capabilities(budget_s)
            if isinstance(version := self.caps.get("index_version"), str) and version:
                self.index_version = version
        except Unavailable as e:
            log.warning("ground provider=%s capabilities unavailable code=%s", self.name, e.reason)

    def _prefix(self) -> str:
        """The namespace of the provider's evidence ids: its declared name. Raises Unavailable when it may not be used at all."""
        caps = self.caps or {}
        name = (caps.get("provider") or {}).get("name") if isinstance(caps.get("provider"), dict) else None
        if caps.get("provenance") != "quotable" or not str(caps.get("contract", "")).startswith("0.") or not (isinstance(name, str) and PREFIX.fullmatch(name)):
            raise Unavailable("unsupported")   # an ungrounded provider may only be a shadow; another contract major is not ours to read
        return name

    async def _ensure_caps(self, deadline_s: float) -> None:
        if self.caps is None:
            if self.clock() - self._caps_try < CAPS_RETRY_S:
                raise Unavailable("caps_unknown")
            await self.refresh_caps(min(CAPS_BUDGET_S, deadline_s / 2))
            if self.caps is None:
                self.breaker.failure()
                raise Unavailable("caps_unknown")
        else:
            self.kick_refresh()

    def kick_refresh(self) -> None:
        """Off the call path: a provider that turned ungrounded, or moved to a new index version, is seen by the next call."""
        if self.caps is not None and self.clock() - self._caps_try >= CAPS_REFRESH_S and not (self._refresh and not self._refresh.done()):
            self._refresh = asyncio.create_task(self.refresh_caps())

    def sent_tags(self, tag) -> list[str]:
        """Only the tags the provider declares: a provider may refuse a tag it does not know."""
        declared = (self.caps or {}).get("tags")
        wanted = (tag,) if isinstance(tag, str) else tag or ()
        return [t for t in wanted if isinstance(declared, list) and t in declared]

    async def search(self, ask: Ask, deadline_s: float) -> tuple[SearchResult, bool]:
        """(result, cacheable). Raises Unavailable."""
        if deadline_s < 0.05:
            raise Unavailable("no_time")
        if self.breaker.blocked():
            raise Unavailable("breaker_open")
        start = self.clock()
        await self._ensure_caps(deadline_s)
        prefix = self._prefix()
        limit = (self.caps.get("limits") or {}).get("max_query_chars") if isinstance(self.caps.get("limits"), dict) else None
        if type(limit) is int and len(ask.query) > limit:
            raise Unavailable("query_too_long")   # never truncated: a shortened question is another question
        if (deadline_s := deadline_s - (self.clock() - start)) < 0.05:
            raise Unavailable("no_time")
        if not self.breaker.allow():
            raise Unavailable("breaker_open")
        try:
            got = await self.client.ground(ask.query, ask.tier, ask.agent, deadline_s, top_k=ask.cfg.top_k, tags=self.sent_tags(ask.tag),
                                           as_of=ask.as_of, prefix=prefix)
        except Unavailable as e:
            if e.retry_after_s:
                self.breaker.trip(e.retry_after_s)   # a 429's Retry-After keeps the primary skipped until it passes
            else:
                self.breaker.failure()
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
        """Provider, its index version, the labels the tier and agent map to, the edition asked for and the question. The tags SENT (not the
        ones asked: before the capabilities load none are sent) and top_k are in it too: they change what the provider returns."""
        return (self.primary.name, self.primary.index_version, labels_for(ask.tier, ask.agent), ask.as_of,
                tuple(sorted(self.primary.sent_tags(ask.tag))), ask.cfg.top_k, normal(ask.query).casefold())

    async def search(self, ask: Ask, remaining_s: float) -> Served:
        """remaining_s: what is left of SEARCH_BUDGET_S after the call-state check. Raises Unavailable when nothing answered."""
        self.primary.kick_refresh()   # also when the answer is in the cache: that is how a changed index version is noticed
        start, key = self.clock(), self._key(ask)
        if (hit := self._cache.get(key)) and start - hit[0] < CACHE_TTL_S:
            return Served(hit[1], "cache")
        reserve = FALLBACK_RESERVE_S if self.fallback else 0.0
        try:
            result, cacheable = await self.primary.search(ask, remaining_s - reserve - GRACE_S)
        except Unavailable as e:
            (log.error if e.reason.startswith("config_") else log.warning)(
                "ground provider=%s unavailable code=%s fallback=%s", self.primary.name, e.reason, self.fallback is not None)
            if self.fallback is None:
                raise
            try:   # the built-in search is bounded too: past the worker's timeout its answer would be thrown away
                answer = await asyncio.wait_for(self.fallback.search(ask), max(MIN_FALLBACK_S, remaining_s - (self.clock() - start)))
            except TimeoutError:
                raise Unavailable("fallback_timeout") from None
            return Served(answer, "builtin", e.reason)
        if cacheable:   # found and none only; the fallback's answers and every Unavailable stay out
            key = self._key(ask)   # again: the answer may have told us a new index version
            self._cache[key] = (start, result)
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_MAX:
                self._cache.popitem(last=False)
        return Served(result, "provider")

    async def aclose(self) -> None:
        await self.primary.client.aclose()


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
    return GroundRouter(RemoteProvider("ground", GroundClient(url, token, server_name=env.get("KNOWLEDGE_GROUND_SERVER_NAME"))), BuiltinProvider(builtin) if fallback == "builtin" else None)
