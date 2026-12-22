"""The grounding file: which providers exist and which routes pick them. Read once at start; a refusal names the file, the entry and the
field, never a value (the strict schema and its error text are the providers file's own: providers.config.read_validated)."""
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from synapse.knowledge.ground.client import DEFAULT_PEER
from synapse.knowledge.passages import DOMAIN_TAGS, SCOPE
from synapse.pki.spec import IDENTITIES
from synapse.providers.config import (
    ENTRY_NAME,
    REPO_ROOT,
    _Strict,
    http_url,
    read_validated,
)

DEFAULT_FILE = REPO_ROOT / "deploy" / "grounding.toml"
OUTER_QUERY_CHARS = 2000   # /search refuses a longer question before any provider is asked; each provider's own limit is the real ceiling


class GroundProvider(_Strict):
    url: str
    secret_file: str = Field(min_length=1)   # a mode-600 file holding the bearer: a literal token is refused by name before this schema runs
    write_secret_file: str | None = Field(None, min_length=1)   # the write bearer, another file: without it the provider is read-only here
    write_tls_dir: str | None = Field(None, min_length=1)   # the folder of the knowledge-ingest client certificate that writes present; needed for an https URL
    server_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None
    peer: str = DEFAULT_PEER
    timeout_s: float | None = Field(None, gt=0)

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
        return self


class Route(_Strict):
    """Matches by scope (the agent label) and/or tag; both given means both match. No scope and no tags is the default route."""
    scope: list[Annotated[str, StringConstraints(pattern=SCOPE.pattern)]] | None = Field(None, min_length=1)
    tags: list[Literal[tuple(sorted(DOMAIN_TAGS))]] | None = Field(None, min_length=1)
    primary: str
    fallback: list[str] = Field([], max_length=3)   # tried in order, only when the one before is unavailable


class GroundingConfig(_Strict):
    default_max_query_chars: int = Field(300, ge=1, le=OUTER_QUERY_CHARS)   # for a provider whose capabilities declare no limit
    providers: dict[str, GroundProvider] = Field(min_length=1)
    route: list[Route] = Field(min_length=1)

    @model_validator(mode="after")
    def _cross(self) -> Self:
        if not all(ENTRY_NAME.fullmatch(n) for n in self.providers):
            raise ValueError("a provider name is letters, digits, _ and -, 1 to 40 characters")
        for i, r in enumerate(self.route, 1):
            chain = [r.primary, *r.fallback]
            if any(n not in self.providers for n in chain):
                raise ValueError(f"route {i} names a provider that is not in providers")
            if len(set(chain)) != len(chain):
                raise ValueError(f"route {i} repeats a provider: the fallback may not be the primary or repeat")
        defaults = [i for i, r in enumerate(self.route) if r.scope is None and r.tags is None]
        if defaults != [len(self.route) - 1]:
            raise ValueError("exactly one route has no scope and no tags (the default), and it comes last")
        return self


def load_grounding(path: Path = DEFAULT_FILE) -> GroundingConfig:
    return read_validated(Path(path), GroundingConfig)
