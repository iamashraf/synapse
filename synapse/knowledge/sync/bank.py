"""Put the bank's own documents to every provider that takes documents. One script, the same client and plan as the service: not the console.

Run at deploy: python -m synapse.knowledge.sync.bank [--dry-run]. It reads grounding.toml and the document folders like the service does,
and prints counts per provider (never document text, never a token). Exit 0 when every document is in the provider, 1 when something is left."""
import argparse
import asyncio
import sys
from pathlib import Path

from synapse.knowledge.doc_routes import store_dirs
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.router import GroundRouter, from_file
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.outbox import CONFLICT, FAILED, SYNCED, Outbox
from synapse.knowledge.sync.plan import plan
from synapse.providers.secrets import ConfigError


def ingest_bank(store: DocStore, router: GroundRouter, outbox: Outbox, *, dry_run: bool = False) -> dict[str, dict[str, int]]:
    """provider -> counts of wanted, synced, pending and failed documents; a dry run adds unrouted, the documents a pass would delete as off the route.
    A provider that does not take documents is left out."""
    engine = SyncEngine(store, router, outbox, include_bank=True)
    try:
        return _run(engine, dry_run)
    finally:
        engine.close()


def _run(engine: SyncEngine, dry_run: bool) -> dict[str, dict[str, int]]:
    outbox, wants = engine.outbox, engine.snapshot()
    out = {}
    for p in engine.writers():
        if p.takes_documents() is not True:
            continue
        mine = {i for i, w in wants.items() if w.op == "put" and p in engine.chain(w)}
        if dry_run:
            try:
                pl = plan(wants, mine, {d.id: d for d in p.ingest.list_documents()})
                synced, unrouted = len(pl.synced.keys() & mine), sum(1 for a in pl.actions if a.op == "unroute")
            except IngestError:
                synced, unrouted = 0, 0
            out[p.name] = {"wanted": len(mine), "synced": synced, "pending": len(mine) - synced, "failed": 0, "unrouted": unrouted}
            continue
        engine.tick_provider(p)
        rows = {r.doc_id: r for r in outbox.rows() if r.provider == p.name and r.doc_id in mine}
        synced = sum(1 for r in rows.values() if r.state == SYNCED)
        failed = sum(1 for r in rows.values() if r.state in (FAILED, CONFLICT))
        out[p.name] = {"wanted": len(mine), "synced": synced, "pending": len(mine) - synced - failed, "failed": failed}
    return out


def open_all() -> tuple[DocStore, GroundRouter, Outbox]:
    store = DocStore(*store_dirs())
    router = from_file()
    for p in router.providers.values():
        if p.ingest is not None:
            asyncio.run(p.refresh_caps())
    return store, router, Outbox(Path(store.approved.parent) / "sync" / "bank.db")


def main(argv: list[str] | None = None) -> int:
    args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    args.add_argument("--dry-run", action="store_true", help="list what each provider holds and say what would be sent; send nothing")
    opts = args.parse_args(argv)
    try:
        store, router, outbox = open_all()
    except ConfigError as e:
        print(f"bank ingest: {e}", file=sys.stderr)
        return 2
    try:
        counts = ingest_bank(store, router, outbox, dry_run=opts.dry_run)
    finally:
        outbox.close()
    for name, c in counts.items():
        print(f"{name}: wanted={c['wanted']} synced={c['synced']} pending={c['pending']} failed={c['failed']}" + (f" unrouted={c['unrouted']}" if "unrouted" in c else ""))
    if not counts:
        print("no provider takes documents from here: nothing to do")
    return 0 if all(c["pending"] == c["failed"] == 0 for c in counts.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
