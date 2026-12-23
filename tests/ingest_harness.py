"""A store, a router over fake providers and a sync engine with a clock the test moves. Test-only."""
import asyncio
import json
import random

from ingest_fakes import READ, WRITE, IngestFake

from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import Route
from synapse.knowledge.ground.ingest_client import IngestClient
from synapse.knowledge.ground.router import GroundRouter, RemoteProvider
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.outbox import Outbox
from synapse.knowledge.sync.send import Sender

FM = "---\naudience: {aud}\napproved_by: gov-team\neffective_date: 2026-01-01\n{extra}---\n# {title}\n\n{body}\n"


class Harness:
    def __init__(self, tmp_path, *fakes: IngestFake, routes=None, write=True):
        self.now = [1000.0]
        self.store = DocStore(tmp_path / "bank", tmp_path / "drafts", tmp_path / "approved", tmp_path / "withdrawn")
        for d in (self.store.bank, self.store.drafts, self.store.approved, self.store.withdrawn):
            d.mkdir(exist_ok=True)
        self.fakes = fakes
        self.providers = {f"p{i}": RemoteProvider(f"p{i}", GroundClient(f.url, READ), judges=True, ingest=IngestClient(f.url, WRITE, timeout_s=1.0) if write else None)
                          for i, f in enumerate(fakes)}
        names = list(self.providers)
        self.router = GroundRouter(self.providers, routes or [Route(primary=names[0], fallback=names[1:])])
        self.db = tmp_path / "data" / "sync.db"
        self.start()

    def start(self):
        """(Re)build the outbox and engine over the same files: what a restart does."""
        self.outbox = Outbox(self.db, clock=lambda: self.now[0])
        self.engine = SyncEngine(self.store, self.router, self.outbox, clock=lambda: self.now[0],
                                 sender=Sender(self.outbox, lambda: self.now[0], random.Random(1)))   # noqa: S311 - jitter in a test, not a secret
        for p in self.providers.values():
            asyncio.run(p.refresh_caps())

    def approve(self, id, aud="public", extra="", title="Fees", body="A wire costs twelve pounds."):
        (self.store.approved / f"{id}.md").write_text(FM.format(aud=aud, extra=extra, title=title, body=body), encoding="utf-8")

    def withdraw(self, id, edition=None):
        src = self.store.approved / f"{id}.md"
        (self.store.withdrawn / f"{id}.md").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        src.unlink()
        (self.store.withdrawn / f"{id}.withdrawn.json").write_text(json.dumps({"withdrawn_by": "gov-team", "withdrawn_at": "2026-02-01T00:00:00Z", **({"superseded_by": edition} if edition else {})}))

    def commit(self, ids):
        """What the approve and withdraw routes do: note under the document lock, then the inline attempt after it is released."""
        with self.store.lock:
            self.engine.note(ids)
        self.engine.attempt(ids)

    def tick(self):
        for p in self.providers.values():
            self.engine.tick_provider(p)

    def row(self, id, provider="p0"):
        return self.outbox.get(id, provider)

    def close(self):
        self.engine.close()
        self.outbox.close()
        for p in self.providers.values():
            p.ingest and p.ingest.close()
