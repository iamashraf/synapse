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
    state: str   # failed > pending > read_only > synced; none when nothing is routed or the document is not tracked. Synced means every provider in step: one that cannot take documents keeps it read_only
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


def doc_sync(want: Want | None, chain: list[RemoteProvider], rows: dict[tuple[str, str], Row]) -> DocSync:
    if want is None:
        return DocSync(NONE)
    each = tuple(_one(p, want, rows.get((want.id, p.name))) for p in chain)
    states = {e.state for e in each}
    return DocSync(next((s for s in (FAILED_STATE, PENDING, READ_ONLY, IN_STEP) if s in states), NONE), each)
