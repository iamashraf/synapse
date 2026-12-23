"""A child process for test_knowledge_documents_sync: the real approve route, killed with os._exit inside the sync engine at a chosen step, as a crash would."""
import os
import sys
from pathlib import Path

from starlette.testclient import TestClient

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import Route
from synapse.knowledge.ground.ingest_client import IngestClient
from synapse.knowledge.ground.router import GroundRouter, RemoteProvider
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.outbox import Outbox

root, step, url, read, write = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]


class State:
    def get_state(self, call_id, token, caller_sid=""):
        return {"state": "verified"}


def die(*a, **k):
    os._exit(7)


store = DocStore(root / "bank", root / "drafts", root / "approved", root / "withdrawn")
router = GroundRouter({"p0": RemoteProvider("p0", GroundClient(url, read), judges=True, ingest=IngestClient(url, write, timeout_s=1.0))}, [Route(primary="p0")])
engine = SyncEngine(store, router, Outbox(root / "data" / "sync.db"))
KNOWLEDGE_READ, KNOWLEDGE_WRITE = "r" * 48, "w" * 48   # the console's tokens for this service: not the provider's
app = create_app(router, lambda s: len(s.split()), callstate=State(), read_token=KNOWLEDGE_READ, write_token=KNOWLEDGE_WRITE, docstore=store, sync=engine,
                 answer_log=AnswerLog(root / "a.db"))
if step == "before_note":
    Outbox.note = die   # committed on disk, no row written
else:
    SyncEngine.attempt = die   # the row is written, the provider never called
TestClient(app).post("/documents/wire-fees/approve", json={"approved_by": "gov-team"}, headers={"Authorization": f"Bearer {KNOWLEDGE_WRITE}"})
os._exit(3)   # the route returned: the crash never happened
