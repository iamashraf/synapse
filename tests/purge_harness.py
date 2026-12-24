"""A Harness (store, router, sync engine over fake providers) with a purge engine over the same providers. Test-only."""
from ingest_harness import Harness
from purge_fakes import PURGE

from synapse.knowledge.ground.purge_client import PurgeClient
from synapse.knowledge.sync.purge import PurgeEngine
from synapse.knowledge.sync.purge_ledger import PurgeLedger


class PurgeHarness(Harness):
    def __init__(self, tmp_path, *fakes, answers=None, **kw):
        super().__init__(tmp_path, *fakes, **kw)
        self.ledger = PurgeLedger(tmp_path / "data" / "purge.db", clock=lambda: self.now[0])
        self.clients = {n: PurgeClient(f.url, PURGE, timeout_s=1.0) for n, f in zip(self.providers, fakes, strict=True)}
        self.purge = PurgeEngine(self.store, self.engine, self.clients, self.ledger, answers, clock=lambda: self.now[0])

    def close(self):
        self.purge.close()
        for c in self.clients.values():
            c.close()
        super().close()

    def withdrawn_doc(self, id, body="A wire costs twelve pounds.", aud="public"):
        """An approved document, sent, then withdrawn and sent: what a purge starts from."""
        self.approve(id, aud=aud, body=body)
        self.commit([id])
        self.withdraw(id)
        self.commit([id])
