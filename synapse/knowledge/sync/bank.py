"""Put the bank's own documents to every provider that takes documents. One script, the same client and plan as the service: not the console.

Run at deploy: python -m synapse.knowledge.sync.bank [--dry-run]. It reads grounding.toml and the document folders like the service does,
and prints counts per provider (never document text, never a token). Exit 0 when every document is in the provider, 1 when something is left."""
import argparse
import asyncio
import os
import sys
from pathlib import Path

from synapse.knowledge.doc_routes import store_dirs
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.router import GroundRouter, from_file
from synapse.knowledge.sync.desired import desired_editions
from synapse.knowledge.sync.engine import ALLOW_SUPERSEDE, SyncEngine
from synapse.knowledge.sync.outbox import CONFLICT, FAILED, SYNCED, Outbox
from synapse.knowledge.sync.plan import plan
from synapse.providers.secrets import ConfigError


def ingest_bank(store: DocStore, router: GroundRouter, outbox: Outbox, *, dry_run: bool = False,
                withdraws: dict[str, list[str]] | None = None, supersedes: dict[str, dict[str, tuple[list[str], list[str]]]] | None = None) -> dict[str, dict[str, int]]:
    """provider -> counts of wanted, synced, pending and failed documents; a dry run adds unrouted, the documents a pass would delete as off the route.
    A provider that does not take documents is left out. A provider whose pass would withdraw documents (an edition's supersedes, not yet withdrawn
    there) gets a "withdraws" count, and `withdraws`, when given, is filled with provider -> those ids: a tombstone is final, so they are shown first.
    `supersedes`, when given, is filled with provider -> edition -> (ids its PUT lists, ids left out because the provider never held them)."""
    engine = SyncEngine(store, router, outbox, include_bank=True)
    try:
        return _run(engine, dry_run, {} if withdraws is None else withdraws, {} if supersedes is None else supersedes)
    finally:
        engine.close()


def _withdrawn_by(wants: dict, mine: set[str], remote: dict, deletes: list[str]) -> list[str]:
    """The ids a pass would tombstone for a front-matter link: those a put lists, and those a plain delete (the new edition already in step) names."""
    return sorted({i for id in mine if wants[id].op == "put" for i in wants[id].doc.supersedes if not (i in remote and remote[i].state == "withdrawn")} | set(deletes))


def _run(engine: SyncEngine, dry_run: bool, withdraws: dict[str, list[str]], supersedes: dict[str, dict[str, tuple[list[str], list[str]]]]) -> dict[str, dict[str, int]]:
    outbox, wants = engine.outbox, engine.snapshot()
    out = {}
    for p in engine.writers():
        if p.takes_documents() is not True:
            continue
        mine = {i for i, w in wants.items() if w.op == "put" and p in engine.chain(w)}
        try:
            held = {d.id: d for d in p.ingest.list_documents()}
        except IngestError:
            held = {}
        everything = {i for i, w in wants.items() if p in engine.chain(w)}   # the deletes too: a link's old id is judged where it is held
        pl = plan(wants, everything, held)
        if shown := {i: (list(w.doc.supersedes), list(pl.dropped.get(i, ()))) for i, w in pl.wants.items() if i in mine and (w.doc.supersedes or i in pl.dropped)}:
            supersedes[p.name] = shown
        if ids := _withdrawn_by(pl.wants, mine, held, [a.id for a in pl.actions if a.op == "delete" and wants[a.id].by_link]):
            withdraws[p.name] = ids
        linked = {i for i in everything if wants[i].by_link}
        if dry_run:
            synced, unrouted = len(pl.synced.keys() & mine), sum(1 for a in pl.actions if a.op == "unroute")
            out[p.name] = {"wanted": len(mine), "synced": synced, "pending": len(mine) - synced, "failed": 0, "unrouted": unrouted}
            if p.name in withdraws:
                out[p.name]["withdraws"] = len(withdraws[p.name])
            continue
        engine.tick_provider(p)
        rows = {r.doc_id: r for r in outbox.rows() if r.provider == p.name and r.doc_id in mine | linked}
        synced = sum(1 for i, r in rows.items() if i in mine and r.state == SYNCED)
        failed = {i for i, r in rows.items() if r.state in (FAILED, CONFLICT)}   # a refused or unconfirmed link's old id counts too: its row is not a put's
        out[p.name] = {"wanted": len(mine), "synced": synced, "pending": len(mine) - synced - len(failed & mine), "failed": len(failed)}
    for name, ids in withdraws.items():
        out[name]["withdraws"] = len(ids)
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
        problems = desired_editions(store, include_bank=True)[1]
        withdraws: dict[str, list[str]] = {}
        shown: dict[str, dict[str, tuple[list[str], list[str]]]] = {}
        counts = ingest_bank(store, router, outbox, dry_run=opts.dry_run, withdraws=withdraws, supersedes=shown)
    finally:
        outbox.close()
    for name, c in counts.items():
        print(f"{name}: wanted={c['wanted']} synced={c['synced']} pending={c['pending']} failed={c['failed']}" + (f" unrouted={c['unrouted']}" if "unrouted" in c else "")
              + (f" withdraws={c['withdraws']} {' '.join(withdraws[name])}" if "withdraws" in c else ""))
    for name, editions in shown.items():
        for id, (sent, dropped) in editions.items():
            print(f"{name}: edition {id} supersedes sent={','.join(sent) or '-'} dropped={','.join(dropped) or '-'}")
    for id, code in sorted(problems.items()):
        print(f"edition link refused: {id} {code}")
    if any(withdraws.values()) and not opts.dry_run and os.environ.get(ALLOW_SUPERSEDE) != "1":
        print(f"withdrawals are final: set {ALLOW_SUPERSEDE}=1 for a run once the ids above are reviewed (--dry-run lists them)")
    if not counts:
        print("no provider takes documents from here: nothing to do")
    return 0 if not problems and all(c["pending"] == c["failed"] == 0 for c in counts.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
