"""What the console shows about a document's trip to the providers: one state per provider and one for the whole. Fixed words and codes only."""
from dataclasses import dataclass

from synapse.knowledge.ground.router import RemoteProvider
from synapse.knowledge.sync.desired import Want
from synapse.knowledge.sync.outbox import CONFLICT, FAILED, SYNCED, Row

READ_ONLY, PENDING, FAILED_STATE, IN_STEP, NONE = "read_only", "pending", "failed", "synced", "none"


@dataclass(frozen=True)
class ProviderSync:
    provider: str
    state: str   # synced, pending, failed or read_only
    code: str | None = None   # the last fixed error code, for a record that is not in step
    index_version: str | None = None   # the provider's version when it confirmed; for a withdrawal, the one from which it never returns the document


@dataclass(frozen=True)
class DocSync:
    state: str   # failed > pending > read_only (a primary takes no documents) > synced; none when nothing is routed or the document is not tracked
    providers: tuple[ProviderSync, ...] = ()


def _one(p: RemoteProvider, want: Want, row: Row | None) -> ProviderSync:
    taken = p.takes_documents()
    if taken is False:
        return ProviderSync(p.name, READ_ONLY)
    if taken is None and row is None:
        return ProviderSync(p.name, PENDING, "caps_unknown")
    if row is None or not row.current(want.op, want.fingerprint):
        return ProviderSync(p.name, PENDING)
    version = (row.withdrawn_index_version or row.index_version) or None
    if row.state == SYNCED:
        return ProviderSync(p.name, IN_STEP, None, version)
    return ProviderSync(p.name, FAILED_STATE if row.state in (FAILED, CONFLICT) else PENDING, row.code or None, version)


def doc_sync(want: Want | None, chain: list[RemoteProvider], rows: dict[tuple[str, str], Row], primaries: set[str]) -> DocSync:
    """read_only only when a primary cannot take documents: a read-only fallback leaves the answer to its primary, which is in step."""
    if want is None:
        return DocSync(NONE)
    each = tuple(_one(p, want, rows.get((want.id, p.name))) for p in chain)
    states = {e.state for e in each}
    for s in (FAILED_STATE, PENDING):
        if s in states:
            return DocSync(s, each)
    if any(e.state == READ_ONLY and e.provider in primaries for e in each):
        return DocSync(READ_ONLY, each)
    return DocSync(next((s for s in (IN_STEP, READ_ONLY) if s in states), NONE), each)
