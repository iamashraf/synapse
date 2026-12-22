"""A child process for test_knowledge_documents_sync: the approve that dies with os._exit at a chosen step, as a crash would."""
import os
import sys
from pathlib import Path

from synapse.knowledge.docstore import DocStore
from synapse.knowledge.sync.desired import desired_state
from synapse.knowledge.sync.outbox import Outbox

root, step = Path(sys.argv[1]), sys.argv[2]
store = DocStore(root / "bank", root / "drafts", root / "approved", root / "withdrawn")
with store.lock:
    store.approve("wire-fees", "gov-team")
    if step == "after_commit":
        os._exit(7)   # committed locally, nothing noted, nothing sent
    want = desired_state(store)["wire-fees"]
    Outbox(root / "data" / "sync.db").note("wire-fees", "p0", want.op, want.fingerprint)
    os._exit(7)   # noted, never sent
