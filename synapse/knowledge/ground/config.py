"""The grounding file: which providers exist and which routes pick them. Read once at start; a refusal names the file, the entry and the
field, never a value (the strict schema and its error text are the providers file's own: providers.config.read_validated)."""
import logging
import re
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from synapse.knowledge.ground.client import DEFAULT_PEER, GRACE_S
from synapse.knowledge.ground.mapping import MAX_ITEM_CHARS
from synapse.knowledge.domain_pack import Tag
from synapse.knowledge.passages import SCOPE
from synapse.pki.spec import IDENTITIES
from synapse.providers.config import (
    ENTRY_NAME,
    REPO_ROOT,
    _Strict,
    http_url,
    read_validated,
)
from synapse.providers.secrets import ConfigError

log = logging.getLogger("synapse.knowledge.ground")
DEFAULT_FILE = REPO_ROOT / "deploy" / "grounding.toml"
BREAKER_THRESHOLD, BREAKER_COOLDOWN_S = 3, 10.0   # a provider's defaults: consecutive failures that open its breaker, and how long it stays open
EVIDENCE_CHARS = 1280   # the evidence budget sent to a provider that sizes its evidence: 320 tokens at 4 characters each
OUTER_QUERY_CHARS = 2000   # /search refuses a longer question before any provider is asked; each provider's own limit is the real ceiling
GROUND_PATH = re.compile(r"(/[A-Za-z0-9_~.-]+)+")   # no scheme, host, query, escape or empty segment can pass; dot segments are refused apart


class GroundProvider(_Strict):
    url: str
    secret_file: str = Field(min_length=1)   # a mode-600 file holding the bearer: a literal token is refused by name before this schema runs
    write_secret_file: str | None = Field(None, min_length=1)   # the write bearer, another file: without it the provider is read-only here
    purge_secret_file: str | None = Field(None, min_length=1)   # the purge bearer, a third file: a leaked write token can withdraw but never destroy; needs the write fields
    write_tls_dir: str | None = Field(None, min_length=1)   # the folder of the knowledge-ingest client certificate that writes present; needed for an https URL
    server_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None
    peer: str = DEFAULT_PEER
    timeout_s: float | None = Field(None, gt=0)
    speaks: bool = True   # false: never named by a route, so it never answers a caller (kept for a later shadow role)
    judges: bool = False   # recorded on the provider: whether its none may be trusted as final
    breaker_threshold: int = Field(BREAKER_THRESHOLD, ge=1, le=100)
    breaker_cooldown_s: float = Field(BREAKER_COOLDOWN_S, gt=0, le=3600)
    max_evidence_chars: int = Field(EVIDENCE_CHARS, ge=1, le=MAX_ITEM_CHARS)   # total over all items; sent only when its capabilities declare supports.evidence_budget
    busy_wait: bool = Field(True, strict=True)   # false: a busy or shed reply fails at once, never waited out inside the caller's deadline
    ground_path: str = "/v1/ground"   # where the ground request goes; capabilities, documents and purge stay on /v1
    requires: list[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]] = []   # supports flags that must be true, else the entry answers unsupported_flag
    store: str | None = None   # the entry that owns the documents this one serves: sync writes only through it. None: this entry's own

    @field_validator("ground_path")
    @classmethod
    def _ground_path(cls, v: str) -> str:
        if not GROUND_PATH.fullmatch(v) or any(s in (".", "..") for s in v.split("/")):
            raise ValueError("ground_path is an absolute path such as /v1/ground: no scheme, host, query, empty or dot segment, or trailing slash")
        return v

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        return http_url(v)

    @field_validator("peer")
    @classmethod
    def _peer(cls, v: str) -> str:
        if not (spec := IDENTITIES.get(v)) or not spec.server:
            raise ValueError("a peer is a stack identity that holds a server certificate (synapse/pki/spec.py)")
        return v

    @model_validator(mode="after")
    def _name_needs_tls(self) -> Self:
        if self.server_name and not self.url.startswith("https://"):
            raise ValueError("server_name needs an https url")
        if self.write_tls_dir and not self.write_secret_file:
            raise ValueError("write_tls_dir needs write_secret_file")
        if self.purge_secret_file and not self.write_secret_file:
            raise ValueError("purge_secret_file needs write_secret_file")
        return self


class Route(_Strict):
    """Matches by scope (the agent label) and/or tag; both given means both match. A question needs ALL its tags in the route's tags; a document
    needs any one of them. No scope and no tags is the default route."""
    name: str | None = Field(None, pattern=rf"^{ENTRY_NAME.pattern}$")   # logged as route=; required once there is more than one route
    scope: list[Annotated[str, StringConstraints(pattern=SCOPE.pattern)]] | None = Field(None, min_length=1)
    tags: list[Tag] | None = Field(None, min_length=1)
    primary: str
    fallback: list[str] = Field([], max_length=3)   # tried in order, only when the one before is unavailable


class GroundingConfig(_Strict):
    mode: Literal["routed", "single"] = "routed"   # single: every question goes to one provider, no fallback; the route table is replaced at load
    single: str | None = None
    verify_evidence: Literal["off", "log", "enforce"] = "log"   # whether evidence must be part of the host's approved text: log counts a mismatch and keeps the item, enforce drops it
    default_max_query_chars: int = Field(300, ge=1, le=OUTER_QUERY_CHARS)   # for a provider whose capabilities declare no limit
    providers: dict[str, GroundProvider] = Field(min_length=1)
    route: list[Route] = Field(min_length=1)

    @model_validator(mode="after")
    def _cross(self) -> Self:
        if not all(ENTRY_NAME.fullmatch(n) for n in self.providers):
            raise ValueError("a provider name is letters, digits, _ and -, 1 to 40 characters")
        for name, e in self.providers.items():
            if e.store is None or e.store == name:
                continue
            if e.store not in self.providers or self.providers[e.store].store not in (None, e.store):
                raise ValueError(f"providers.{name}: store names an entry that is not in providers or does not own its store")
            if e.write_secret_file or e.purge_secret_file or e.write_tls_dir:
                raise ValueError(f"providers.{name}: an entry on another entry's store has no write fields: documents go through the store's own entry")
        for i, r in enumerate(self.route, 1):
            chain = [r.primary, *r.fallback]
            if any(n not in self.providers for n in chain):
                raise ValueError(f"route {i} names a provider that is not in providers")
            if len(set(chain)) != len(chain):
                raise ValueError(f"route {i} repeats a provider: the fallback may not be the primary or repeat")
        if len(self.route) > 1:
            names = [r.name for r in self.route]
            if None in names:
                raise ValueError("every route needs a name once there is more than one")
            if len(set(names)) != len(names):
                raise ValueError("route names must be different")
        for i, r in enumerate(self.route, 1):
            if not all(self.providers[n].speaks for n in (r.primary, *r.fallback)):
                raise ValueError(f"route {i} names a provider that does not speak (speaks = false)")
        for i, r in enumerate(self.route, 1):
            if self.mode == "routed" and not any(self.providers[n].judges for n in (r.primary, *r.fallback)):
                raise ValueError(f"route {i} has no provider with judges = true: a score gate's none is never final, so nothing could end in the refusal line")
        if self.mode == "single":
            if self.single is None:
                raise ValueError("mode single needs single, the name of one provider")
            if self.single not in self.providers:
                raise ValueError("single names a provider that is not in providers")
            if not self.providers[self.single].speaks:
                raise ValueError("single names a provider that does not speak (speaks = false)")
        elif self.single is not None:
            raise ValueError("single is read only when mode is single")
        defaults = [i for i, r in enumerate(self.route) if r.scope is None and r.tags is None]
        if defaults != [len(self.route) - 1]:
            raise ValueError("exactly one route has no scope and no tags (the default), and it comes last")
        return self


def load_grounding(path: Path = DEFAULT_FILE) -> GroundingConfig:
    cfg = read_validated(Path(path), GroundingConfig)
    if cfg.mode == "single":
        if not cfg.providers[cfg.single].judges:
            log.error("single names a provider that does not judge: measurement only")   # its none is the refusal line and its low found a search-down: wrong on a call stack
        cfg = cfg.model_copy(update={"route": [Route(name="single", primary=cfg.single)]})
    return cfg


def check_route_budgets(routes: list[Route], providers: dict[str, GroundProvider], budget_s: float, file: str) -> None:
    """Each route's providers wait their own timeout_s plus the client's grace, one after the other: the sum must fit the search budget, or a
    fallback would never get its full time. A provider with no timeout_s takes what is left, so it adds nothing here."""
    for i, r in enumerate(routes, 1):
        total = sum(min(t, budget_s - GRACE_S) + GRACE_S for n in (r.primary, *r.fallback) if (t := providers[n].timeout_s) is not None)
        if total > budget_s + 1e-9:
            raise ConfigError(f"{file}: route {r.name or i}: its providers' timeout_s add up to {total:.2f} s, over the search budget of {budget_s:.2f} s; "
                              f"shorten a timeout_s or drop a fallback")
