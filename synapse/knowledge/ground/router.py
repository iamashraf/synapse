"""The provider layer behind POST /search: grounding providers chosen by route (deploy/grounding.toml).

Policy: a none is final: no retry, and no other provider of any route is asked. Only Unavailable moves on, to the next fallback of the
same route, else it reaches the caller as "search unavailable", which the worker says as its search-down line, not as a refusal.
Unavailable is never cached."""
import asyncio
import logging
import os
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from synapse.knowledge.ground import write_identity
from synapse.knowledge.ground.client import GRACE_S, GroundClient
from synapse.knowledge.ground.config import (
    BREAKER_COOLDOWN_S,
    BREAKER_THRESHOLD,
    DEFAULT_FILE,
    Route,
    check_route_budgets,
    load_grounding,
)
from synapse.knowledge.ground.ingest_client import IngestClient
from synapse.knowledge.ground.mapping import PREFIX, Unavailable, labels_for
from synapse.knowledge.idtokens import normal
from synapse.knowledge.result import SearchResult
from synapse.knowledge.settings import RetrievalSettings
from synapse.knowledge.timeout import knowledge_timeout_s
from synapse.providers.config import REPO_ROOT
from synapse.providers.secrets import ConfigError, read_secret_file
from synapse.tls.switch import require_tls

log = logging.getLogger("synapse.knowledge.ground")
REPLY_S = 0.2   # the reply's own hop back to the worker
SEARCH_BUDGET_S = knowledge_timeout_s() - REPLY_S   # the worker's knowledge timeout (workers/knowledge_client.py TIMEOUT) less the reply's hop
CAPS_BUDGET_S, CAPS_RETRY_S = 1.0, 10.0
CAPS_REFRESH_S = 5.0   # how stale the provider's index version may be: a changed version changes the cache key, so a withdrawn document leaves within this
INGEST_TIMEOUT_S = 5.0   # one write call, when the entry names no timeout_s
CACHE_TTL_S, CACHE_MAX = 60.0, 256   # shortcut: in memory per process, oldest dropped first; a shared store with more than one replica


@dataclass(frozen=True)
class Served:
    """The answer, who gave it (a provider's name, or "cache") and the first code a provider of the route failed with before it: fixed codes, for the log."""
    result: SearchResult
    by: str
    primary_error: str = "-"
    provider: str = ""   # the provider whose answer it is, also when `by` is "cache"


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
    """Opens after `threshold` consecutive failures (the provider's breaker_threshold), or at once for a 429 with Retry-After (trip). After the cooldown one probe
    goes through; a probe that never reports back (the worker cancelled it) frees the next one a cooldown later."""

    def __init__(self, clock=time.monotonic, *, threshold: int = BREAKER_THRESHOLD, cooldown_s: float = BREAKER_COOLDOWN_S):
        self.clock, self.threshold, self.cooldown_s = clock, threshold, cooldown_s
        self.failures, self.open_until, self.probe_until = 0, 0.0, 0.0

    def blocked(self) -> bool:
        return self.failures >= self.threshold and self.clock() < max(self.open_until, self.probe_until)

    def allow(self) -> bool:
        if self.blocked():
            return False
        if self.failures >= self.threshold:
            self.probe_until = self.clock() + self.cooldown_s
        return True

    def success(self) -> None:
        self.failures, self.probe_until = 0, 0.0

    def failure(self) -> None:
        self.failures, self.probe_until = self.failures + 1, 0.0
        if self.failures >= self.threshold:
            self.open_until = self.clock() + self.cooldown_s

    def trip(self, seconds: float) -> None:
        self.failures, self.probe_until, self.open_until = self.threshold, 0.0, self.clock() + seconds


class RemoteProvider:
    """A provider over HTTP. Nothing contacts it at construction: one that is down at start leaves the service degraded, not stopped.
    Its capabilities decide whether it may be used at all, so none of its evidence is accepted before they have loaded."""

    def __init__(self, name: str, client: GroundClient, clock=time.monotonic, *, timeout_s: float | None = None, max_query_chars: int = 300,
                 ingest: IngestClient | None = None, judges: bool = False, breaker_threshold: int = BREAKER_THRESHOLD,
                 breaker_cooldown_s: float = BREAKER_COOLDOWN_S):
        self.name, self.client, self.clock, self.ingest = name, client, clock, ingest   # ingest: the write client, None for a provider that is read-only here
        self.timeout_s = timeout_s   # the router caps this provider's deadline at it
        self.max_query_chars = max_query_chars   # used only when the capabilities declare no limit of their own
        self.index_version: str | None = None   # the last one the provider reported: a change of content changes the cache key
        self.caps: dict | None = None
        self.judges = judges   # whether its none may be trusted as final: recorded here, used by the evidence rules
        self.breaker = Breaker(clock, threshold=breaker_threshold, cooldown_s=breaker_cooldown_s)
        self.write_breaker = Breaker(clock)   # the write path's own: a refused document or a failed write never opens the read breaker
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
            (log.error if e.reason.startswith("config_") else log.warning)("ground provider=%s capabilities unavailable code=%s", self.name, e.reason)
        except Exception as e:   # a bug or an odd error: the old capabilities stay, and the type is logged, never its text
            log.error("ground provider=%s capabilities unavailable code=error type=%s", self.name, type(e).__name__)

    def takes_documents(self) -> bool | None:
        """True when a write client is configured and the capabilities declare supports.ingest; None until the capabilities have loaded."""
        if self.ingest is None:
            return False
        if self.caps is None:
            return None
        supports = self.caps.get("supports")
        return isinstance(supports, dict) and supports.get("ingest") is True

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
        if len(ask.query) > (limit if type(limit) is int else self.max_query_chars):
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
        except Exception as e:   # anything else is an outage too: the breaker counts it and the next provider is asked
            self.breaker.failure()
            log.error("ground provider=%s search raised type=%s", self.name, type(e).__name__)
            raise Unavailable("error") from None
        self.breaker.success()
        self.index_version = got.index_version
        return got.result, got.cacheable


class GroundRouter:
    """Routes pick providers by the call's agent scope and tags; the first route in file order that matches wins, the last one matches all."""

    def __init__(self, providers: dict[str, RemoteProvider], routes: list[Route], clock=time.monotonic, mode: str = "routed"):
        self.providers, self.routes, self.clock, self.mode = providers, routes, clock, mode
        self.withdrawn: Callable[[], frozenset[str]] = frozenset   # the ids Synapse has withdrawn: no provider's evidence may name one (contract I3)
        self._cache: OrderedDict[tuple, tuple[float, SearchResult]] = OrderedDict()

    def route_for(self, scope: str, tags: set[str]) -> Route:
        """The question's route: the first whose scope matches and whose tags hold ALL of the ask's tags. An untyped ask (no tags) and an
        out-of-type one reach the default route."""
        return next(r for r in self.routes if (r.scope is None or scope in r.scope) and (r.tags is None or (tags and tags <= set(r.tags))))

    def routes_for_document(self, scope: str, tags: tuple[str, ...]) -> list[Route]:
        """Every route a document belongs to: whose scope matches and that shares a tag with it. The default route is always one."""
        return [r for r in self.routes if (r.scope is None or scope in r.scope) and (r.tags is None or set(tags) & set(r.tags))]

    def _route(self, ask: Ask) -> Route:
        return self.route_for(ask.scope, {ask.tag} if isinstance(ask.tag, str) else set(ask.tag or ()))

    def route_name(self, ask: Ask) -> str:
        return self._route(ask).name or "-"

    def _key(self, p: RemoteProvider, ask: Ask) -> tuple:
        """The serving provider, its index version, the labels the tier and agent map to, the edition asked for and the question. The tags SENT
        (not the ones asked: before the capabilities load none are sent) and top_k are in it too: they change what the provider returns."""
        return (p.name, p.index_version, labels_for(ask.tier, ask.agent), ask.as_of,
                tuple(sorted(p.sent_tags(ask.tag))), ask.cfg.top_k, normal(ask.query).casefold())

    def _screen(self, p: RemoteProvider, result: SearchResult) -> tuple[SearchResult, bool]:
        """(result, whole). Evidence whose document is withdrawn is dropped, fail closed and loudly: a provider that still serves it is faulty.
        Nothing left is Unavailable, never a none: it says nothing about the corpus."""
        gone = self.withdrawn()
        kept = [(ps, s) for ps, s in result.passages if ps.doc_id not in gone]
        if len(kept) == len(result.passages):
            return result, True
        log.error("ground provider=%s served %d evidence items of withdrawn documents: dropped", p.name, len(result.passages) - len(kept))
        if not kept:
            raise Unavailable("withdrawn_evidence")
        return SearchResult(result.status, result.gate_score, kept), False

    async def search(self, ask: Ask, remaining_s: float) -> Served:
        """remaining_s: what is left of SEARCH_BUDGET_S after the call-state check. Raises the last Unavailable when nothing in the route answered."""
        route = self._route(ask)
        chain = [self.providers[n] for n in (route.primary, *route.fallback)]
        for p in chain:
            p.kick_refresh()   # also when the answer is in the cache: that is how a changed index version is noticed
        start, first_error, last = self.clock(), "-", None
        for i, p in enumerate(chain):
            try:
                if (hit := self._cache.get(self._key(p, ask))) and start - hit[0] < CACHE_TTL_S:
                    return Served(self._screen(p, hit[1])[0], "cache", first_error, p.name)
                deadline = remaining_s - (self.clock() - start) - GRACE_S
                result, cacheable = await p.search(ask, min(deadline, p.timeout_s or deadline))
                result, whole = self._screen(p, result)
                cacheable = cacheable and whole
            except Unavailable as e:
                if e.reason == "query_too_long":   # no provider's answer to that, and no outage: the question is refused, never truncated
                    log.info("ground provider=%s refused the query as too long", p.name)
                    raise
                (log.error if e.reason.startswith("config_") or e.reason == "error" else log.warning)(
                    "ground provider=%s unavailable code=%s fallbacks_left=%d", p.name, e.reason, len(chain) - i - 1)
                first_error, last = (e.reason if first_error == "-" else first_error), e
                continue
            if cacheable:   # found and none only; every Unavailable stays out
                key = self._key(p, ask)   # again: the answer may have told us a new index version
                self._cache[key] = (start, result)
                self._cache.move_to_end(key)
                while len(self._cache) > CACHE_MAX:
                    self._cache.popitem(last=False)
            return Served(result, p.name, first_error, p.name)
        raise last

    async def probe(self) -> list[str]:
        """Loads every provider's capabilities now; names those that did not load or may not be used. A run's preflight: no search is sent."""
        for p in self.providers.values():
            await p.refresh_caps()
        return [name for name, p in self.providers.items() if not p.usable()]

    def caps_loaded(self) -> dict[str, bool]:
        """Per provider: whether its capabilities have loaded (until then none of its evidence is used). For /healthz."""
        return {name: p.caps is not None for name, p in self.providers.items()}

    async def aclose(self) -> None:
        for p in self.providers.values():
            await p.client.aclose()
            if p.ingest:
                p.ingest.close()


def grounding_file(env: Mapping[str, str] = os.environ) -> Path:
    return Path(env.get("KNOWLEDGE_GROUNDING_FILE") or DEFAULT_FILE)


def from_file(path: Path | None = None, env: Mapping[str, str] = os.environ, *, ingest: bool = True, fallbacks: bool = True) -> GroundRouter:
    """Builds the router from the grounding file. A bearer is read from the entry's secret_file, never from the file or the environment.
    A refusal is a ConfigError naming the file and entry, never a value. A provider that is down is not checked here: it leaves the service degraded
    (GroundRouter.probe checks it, for a run that must not start without it). `ingest=False` is for a run that only searches (the answer gate): the write
    fields are not read, so a host file whose write token or certificate is not there yet does not stop it. Only the providers a route names are built, so an
    entry no route uses needs none of its files. `fallbacks=False` drops every route's fallbacks first: the answer gate, which accepts no other provider's answer."""
    path = Path(path) if path else grounding_file(env)
    cfg = load_grounding(path)
    routes = cfg.route if fallbacks else [r.model_copy(update={"fallback": []}) for r in cfg.route]
    check_route_budgets(routes, cfg.providers, SEARCH_BUDGET_S, path.name)
    used = {n for r in routes for n in (r.primary, *r.fallback)}
    providers = {}
    for name, e in cfg.providers.items():
        if name not in used:
            continue
        where = f"{path.name}: providers.{name}"
        if e.url.startswith("https://"):
            if not env.get("TLS_CLIENT_DIR"):
                raise ConfigError(f"{where}: an https URL needs client certificates (TLS_CLIENT_DIR), and this stack has none")
        elif require_tls(env) or env.get("TLS_CLIENT_DIR"):   # the bearer and the caller's question must not cross a TLS stack in cleartext
            raise ConfigError(f"{where}: a plain http URL is refused: this stack uses mutual TLS (TLS_CLIENT_DIR or SYNAPSE_REQUIRE_TLS=1)")
        # a relative secret_file is read from the repo root (deploy/grounding.host.toml), never from wherever the run started
        token = read_secret_file(str(REPO_ROOT / e.secret_file), entry=f"{path.name} providers.{name}").reveal()
        try:
            client = GroundClient(e.url, token, server_name=e.server_name, peer=e.peer)
        except ValueError as err:
            raise ConfigError(f"{where}: {err}") from None
        reach = SEARCH_BUDGET_S - GRACE_S   # the most a provider's deadline can ever be: its own timeout_s above it would never be honoured
        if e.timeout_s is not None and e.timeout_s > reach:
            log.warning("%s: timeout_s clamped to %.2f: KNOWLEDGE_TIMEOUT_S leaves no more; raise KNOWLEDGE_TIMEOUT_S to use it", where, reach)
            e = e.model_copy(update={"timeout_s": reach})
        write = None
        if ingest and e.write_secret_file:
            write_token = read_secret_file(str(REPO_ROOT / e.write_secret_file), entry=f"{path.name} providers.{name} write").reveal()
            if write_token == token:
                raise ConfigError(f"{where}: the write token is the read token: the two credentials must differ")
            try:
                if e.url.startswith("https://"):   # a write presents its own client certificate: with none, or the read one, nothing is written
                    if not e.write_tls_dir:
                        raise ValueError("an https provider with a write token needs write_tls_dir, the knowledge-ingest certificate folder")
                    tls_dir = write_identity.check(str(REPO_ROOT / e.write_tls_dir), env.get("TLS_CLIENT_DIR"))
                else:
                    tls_dir = None
                write = IngestClient(e.url, write_token, timeout_s=e.timeout_s or INGEST_TIMEOUT_S, server_name=e.server_name, peer=e.peer, tls_dir=tls_dir)
            except (ValueError, OSError) as err:
                raise ConfigError(f"{where}: {err}") from None
        providers[name] = RemoteProvider(name, client, timeout_s=e.timeout_s, max_query_chars=cfg.default_max_query_chars, ingest=write, judges=e.judges,
                                         breaker_threshold=e.breaker_threshold, breaker_cooldown_s=e.breaker_cooldown_s)
    return GroundRouter(providers, routes, mode=cfg.mode)
