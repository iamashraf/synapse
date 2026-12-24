"""The provider layer behind POST /search: grounding providers chosen by route (deploy/grounding.toml).

Policy: a none from a provider that judges (judges = true) is final: no retry, and no other provider of any route is asked. Only Unavailable moves on, to the
next fallback of the same route, else it reaches the caller as "search unavailable", which the worker says as its search-down line, not as a refusal.
A provider that does not judge (a score gate only) is never final: its none and its low-confidence found are Unavailable too (none_unjudged, low_unjudged).
Evidence is checked against the host's approved documents (ground/evidence.py) before it is used. Unavailable is never cached."""
import asyncio
import logging
import os
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from synapse.knowledge.editions import EditionTable
from synapse.knowledge.ground import telemetry, write_identity
from synapse.knowledge.ground.client import GRACE_S, GroundClient
from synapse.knowledge.ground.config import (
    DEFAULT_FILE,
    Route,
    check_route_budgets,
    load_grounding,
)
from synapse.knowledge.ground.evidence import ApprovedDoc, Lookup, in_scope, verify
from synapse.knowledge.ground.ingest_client import IngestClient
from synapse.knowledge.ground.mapping import Unavailable, labels_for
from synapse.knowledge.ground.pastview import in_range
from synapse.knowledge.ground.provider import NONE_UNJUDGED, Ask, RemoteProvider
from synapse.knowledge.idtokens import normal
from synapse.knowledge.result import SearchResult
from synapse.knowledge.timeout import knowledge_timeout_s
from synapse.providers.config import REPO_ROOT
from synapse.providers.secrets import ConfigError, read_secret_file
from synapse.tls.switch import require_tls

log = logging.getLogger("synapse.knowledge.ground")
REPLY_S = 0.2   # the reply's own hop back to the worker
SEARCH_BUDGET_S = knowledge_timeout_s() - REPLY_S   # the worker's knowledge timeout (workers/knowledge_client.py TIMEOUT) less the reply's hop
INGEST_TIMEOUT_S = 5.0   # one write call, when the entry names no timeout_s
CACHE_TTL_S, CACHE_MAX = 60.0, 256   # shortcut: in memory per process, oldest dropped first; a shared store with more than one replica


@dataclass(frozen=True)
class Served:
    """The answer, who gave it (a provider's name, or "cache") and the first code a provider of the route failed with before it: fixed codes, for the log."""
    result: SearchResult
    by: str
    primary_error: str = "-"
    provider: str = ""   # the provider whose answer it is, also when `by` is "cache"
    why: str = ""   # why this route and provider: tags, scope, default, or fallback:<the code the one before failed with>
    provider_ms: float = 0.0   # the provider's own time for this answer; 0 from the cache
    breaker: str = "closed"   # the serving provider's breaker after the call
    verify: str = "-"   # evidence against the approved documents: ok, mismatch (kept, log mode), dropped, cached, off or - (nothing to check)
    budget: int | None = None   # the max_evidence_chars the serving provider was sent, None when it sizes nothing
    wait_ms: float = 0.0   # time spent waiting out a busy provider before it answered, kept out of provider_ms


INGEST_FORMATS = {"okf_v2": "okf_nav"}   # an ingest format and the supports flag an entry must require, and its live provider declare, to offer it


def _past(ask: Ask) -> bool:
    return ask.as_of is not None or ask.include_superseded


class GroundRouter:
    """Routes pick providers by the call's agent scope and tags; the first route in file order that matches wins, the last one matches all."""

    def __init__(self, providers: dict[str, RemoteProvider], routes: list[Route], clock=time.monotonic, mode: str = "routed", verify: str = "log"):
        self.providers, self.routes, self.clock, self.mode, self.verify = providers, routes, clock, mode, verify
        self.withdrawn: Callable[[], frozenset[str]] = frozenset   # the ids Synapse has withdrawn: no provider's evidence may name one (contract I3)
        self.superseded: Callable[[], frozenset[str]] = frozenset   # the ids a newer edition replaced: served only on a past-period ask (contract v0.4 E16)
        self.editions: EditionTable | None = None   # the host's own dates for each edition: a past-period answer is labelled and filtered by them
        self.approved: Lookup | None = None   # the host's approved text of a document id (knowledge/approved.py): what evidence is checked against
        self._cache: OrderedDict[tuple, tuple[float, SearchResult]] = OrderedDict()

    def forget(self) -> None:
        """Drop every cached answer. A purge calls it before it is acknowledged, so a purged text is never served from the cache while index_version catches up."""
        self._cache.clear()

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
        (not the ones asked: before the capabilities load none are sent), top_k and the evidence budget sent are in it too: they change what the provider returns."""
        return (p.name, p.index_version, labels_for(ask.tier, ask.agent), ask.as_of, ask.include_superseded, ask.window,
                tuple(sorted(p.sent_tags(ask.tag))), ask.cfg.top_k, p.sent_budget(), normal(ask.query).casefold())

    def _screen(self, p: RemoteProvider, result: SearchResult, past: bool = False) -> tuple[SearchResult, bool]:
        """(result, whole). Evidence whose document is withdrawn is dropped, fail closed and loudly: a provider that still serves it is faulty.
        Nothing left is Unavailable, never a none: it says nothing about the corpus."""
        withdrawn = self.withdrawn()
        replaced = frozenset() if past else self.superseded() - withdrawn
        kept = [(ps, s) for ps, s in result.passages if ps.doc_id not in withdrawn and ps.doc_id not in replaced]
        if len(kept) == len(result.passages):
            return result, True
        gone = sum(1 for ps, _ in result.passages if ps.doc_id in withdrawn)
        if gone:
            log.error("ground provider=%s served %d evidence items of withdrawn documents: dropped", p.name, gone)
        if gone < len(result.passages) - len(kept):   # a replaced edition is expected while its successor is going in (both are current for a while): not a fault
            log.warning("ground provider=%s served %d evidence items of replaced editions on a default ask: dropped", p.name, len(result.passages) - len(kept) - gone)
        if not kept:
            raise Unavailable("withdrawn_evidence")
        return SearchResult(result.status, result.gate_score, kept), False

    def _writers(self, doc: ApprovedDoc) -> set[str]:
        """The stores the document is routed to: the entries sync writes it to."""
        return {self.providers[n].store for r in self.routes_for_document(doc.scope, tuple(doc.tags)) for n in (r.primary, *r.fallback)}

    async def _lookup(self, p: RemoteProvider, route: Route, result: SearchResult) -> Lookup | None:
        """The host's record of each document the result cites, one lookup per document and off the event loop (a lookup reads files). None when
        nothing will be checked."""
        if not result.passages or (self.verify == "off" and (p.judges or not route.tags)):
            return None
        approved = self.approved
        ids = sorted({ps.doc_id for ps, _ in result.passages})
        return (await asyncio.to_thread(lambda: {i: approved(i) for i in ids} if approved else {})).get

    def _vet(self, p: RemoteProvider, route: Route, ask: Ask, result: SearchResult, lookup: Lookup | None) -> tuple[SearchResult, bool, str]:
        """(result, whole, verify verdict). A provider that does not judge keeps to the route's types (judged by the host's own record of each document,
        in every verify mode), and every provider's evidence must be part of its approved document, routed to the provider and readable by the caller
        (verify_evidence). Dropped items are logged by id and reason, never text; nothing left is Unavailable, never a none."""
        items, verdict = result.passages, "-"
        if not p.judges and route.tags and items:
            kept, bad = in_scope(items, lookup, route.tags)
            if bad:
                codes = {why for _, why in bad}
                log.error("ground provider=%s served %d evidence items outside route=%s codes=%s: dropped", p.name, len(bad), route.name or "-", ",".join(sorted(codes)))
                if not kept:
                    raise Unavailable("document_unavailable" if codes == {"document_unavailable"} else "out_of_scope")
                items = kept
        if self.verify != "off" and items:
            kept, bad = verify(items, lookup, lambda d: p.store in self._writers(d), labels_for(ask.tier, ask.agent))
            verdict = "ok"
            if bad:
                by_code = Counter(why for _, why in bad)
                for why, n in by_code.items():
                    telemetry.evidence_rejected(p.name, why, n)
                codes = ",".join(sorted(by_code))
                (log.error if self.verify == "enforce" else log.warning)(
                    "ground provider=%s evidence failed verification verify=%s failed=%d of=%d codes=%s ids=%s", p.name, self.verify, len(bad), len(items), codes,
                    ",".join(i for i, _ in bad))
                verdict = "mismatch"
                if self.verify == "enforce":
                    if not kept:
                        raise Unavailable("unverified_evidence")
                    items, verdict = kept, "dropped"
        return (result if items is result.passages else SearchResult(result.status, result.gate_score, items)), items is result.passages, verdict

    async def _ask(self, p: RemoteProvider, route: Route, ask: Ask, deadline_s: float, waits: list[float] | None = None) -> tuple[SearchResult, bool, str]:
        """(result, cacheable, verify verdict) of one provider. Raises Unavailable."""
        result, cacheable = await p.search(ask, deadline_s, waits)
        result, whole = self._screen(p, result, _past(ask))
        result, vetted, verdict = self._vet(p, route, ask, result, await self._lookup(p, route, result))
        return in_range(p.name, p.retains(), ask, self.editions, result), cacheable and whole and vetted, verdict

    async def _recheck(self, p: RemoteProvider, route: Route, ask: Ask, cached: SearchResult) -> tuple[SearchResult, str] | None:
        """A cached answer as the documents are now: (result, verdict), or None when it no longer holds whole (a document changed, was withdrawn or is no
        longer approved), so the provider is asked again. A log-mode mismatch is reported again, not hidden behind "cached"."""
        try:
            result, whole = self._screen(p, cached, _past(ask))
            result, vetted, verdict = self._vet(p, route, ask, result, await self._lookup(p, route, result))
        except Unavailable:
            return None
        return (result, "cached" if verdict in ("ok", "-") else verdict) if whole and vetted else None

    async def search(self, ask: Ask, remaining_s: float) -> Served:
        """remaining_s: what is left of SEARCH_BUDGET_S after the call-state check. Raises the last Unavailable when nothing in the route answered."""
        route = self._route(ask)
        chain = [self.providers[n] for n in (route.primary, *route.fallback)]
        if self.editions:
            await asyncio.to_thread(self.editions.fresh)   # the table reads files: off the event loop, so the screens below only read memory
        if _past(ask):
            chain.sort(key=lambda p: not p.retains())   # stable: the first provider that keeps history is asked first
        for p in chain:
            p.kick_refresh()   # also when the answer is in the cache: that is how a changed index version is noticed
        start, first_error, last = self.clock(), "-", None
        for i, p in enumerate(chain):
            why = "tags" if route.tags else "scope" if route.scope else "default"
            if i:
                why = f"fallback:{first_error}"
            began, waits = time.perf_counter(), [] if len(chain) == 1 else None   # a busy provider is waited for only when there is no fallback to go to
            try:
                if (hit := self._cache.get(key := self._key(p, ask))) and start - hit[0] < CACHE_TTL_S:
                    if again := await self._recheck(p, route, ask, hit[1]):
                        return Served(again[0], "cache", first_error, p.name, why, 0.0, p.breaker.state(), again[1], p.sent_budget())
                    self._cache.pop(key, None)
                deadline = remaining_s - (self.clock() - start) - GRACE_S
                result, cacheable, verdict = await self._ask(p, route, ask, min(deadline, p.timeout_s or deadline), waits)
            except Unavailable as e:
                spent = time.perf_counter() - began - sum(waits or ())
                if e.reason == NONE_UNJUDGED and len(chain) == 1:   # nobody to ask instead: a none as today, but never cached
                    telemetry.provider_call(p.name, route.name, "none", "ok", spent)
                    return Served(SearchResult("not_in_context", 0.0, []), p.name, first_error, p.name, why, spent * 1000, p.breaker.state())
                telemetry.provider_call(p.name, route.name, "unavailable", e.reason, spent)
                if ask.speculative and e.reason in ("busy", "overloaded"):   # busy at once, never a fallback's answer or outage: the turn's own search follows
                    raise
                if e.reason == "query_too_long":   # no provider's answer to that, and no outage: the question is refused, never truncated
                    log.info("ground provider=%s refused the query as too long", p.name)
                    raise
                (log.error if e.reason.startswith("config_") or e.reason == "error" else log.warning)(
                    "ground provider=%s unavailable code=%s fallbacks_left=%d", p.name, e.reason, len(chain) - i - 1)
                first_error, last = (e.reason if first_error == "-" else first_error), e
                continue
            spent = time.perf_counter() - began - sum(waits or ())
            telemetry.provider_call(p.name, route.name, "found" if result.status == "ok" else "none", "ok", spent)
            if cacheable:   # found and none only; every Unavailable stays out
                key = self._key(p, ask)   # again: the answer may have told us a new index version
                self._cache[key] = (start, result)
                self._cache.move_to_end(key)
                while len(self._cache) > CACHE_MAX:
                    self._cache.popitem(last=False)
            return Served(result, p.name, first_error, p.name, why, spent * 1000, p.breaker.state(), verdict, p.sent_budget(),
                          sum(waits or ()) * 1000)
        raise last

    async def probe(self) -> list[str]:
        """Loads every provider's capabilities now; names those that did not load or may not be used. A run's preflight: no search is sent."""
        for p in self.providers.values():
            await p.refresh_caps()
        return [name for name, p in self.providers.items() if not p.usable()]

    async def snapshot(self) -> dict:
        """The providers view (GET /documents/_providers): each entry's ground path, required flags against its live capabilities, store and health,
        and the ingest formats on offer. Capabilities are fetched again where due. No URL, token, peer or raw capabilities leave here."""
        await asyncio.gather(*(p.refresh_due() for p in self.providers.values()))
        rows = [{"name": n, "ground_path": p.client.ground_path, "store": p.store, "requires": [{"flag": f, "state": p.flag(f)} for f in p.requires],
                 "health": p.health(), "breaker": p.breaker.state()} for n, p in self.providers.items()]
        return {"providers": rows, "ingest_formats": [f for f in INGEST_FORMATS if self._offered(f)]}

    async def offers(self, fmt: str) -> bool:
        """For an upload in that format: the entries that could offer it are fetched again where due, then checked."""
        await asyncio.gather(*(p.refresh_due() for p in self.providers.values() if INGEST_FORMATS[fmt] in p.requires))
        return self._offered(fmt)

    def _offered(self, fmt: str) -> bool:
        """Whether an entry that requires the format's flag is usable on capabilities fetched at most CAPS_REFRESH_S ago: never by name or version, unknown is no."""
        return any(INGEST_FORMATS[fmt] in p.requires and p.fresh() and p.health() == "ok" for p in self.providers.values())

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
    used |= {cfg.providers[n].store for n in used if cfg.providers[n].store}   # a store's owner is built even when no route names it: sync writes through it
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
            client = GroundClient(e.url, token, server_name=e.server_name, peer=e.peer, ground_path=e.ground_path)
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
                                         breaker_threshold=e.breaker_threshold, breaker_cooldown_s=e.breaker_cooldown_s, evidence_chars=e.max_evidence_chars,
                                         requires=tuple(e.requires), store=e.store, busy_wait=e.busy_wait)
    return GroundRouter(providers, routes, mode=cfg.mode, verify=cfg.verify_evidence)
