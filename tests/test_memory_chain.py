"""Memory's erasure and fact rows go through the signed audit chain; the backup restore reads the chain and the old jsonl."""
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.verify import verify_dir
from synapse.memory.app import create_app
from tests.test_memory import Clock, FakeCallState
from tests.test_memory_layers import claim, result
from tests.test_mem0_store import WordEmbedder

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import backup_store  # noqa: E402

CALL = "e" * 32
STAFF = {"X-Staff-Token": "s" * 40}


@pytest.fixture
def chained(tmp_path, monkeypatch):
    (tmp_path / "staff").write_text("s" * 40)
    (tmp_path / "staff").chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(tmp_path / "staff"))
    keys = tmp_path / "keys"
    keygen(keys, if_absent=True)
    mem = tmp_path / "memory"
    chain = Chain("memory", mem / "audit", KeyRing(keys))
    chain.open()
    clock = Clock()
    calls = FakeCallState()
    calls.calls[CALL] = (f"tok-{CALL}", "ended", "C1001")  # a chain row holds only a hex call id
    app = create_app(calls, str(mem / "memory.db"), now=clock, embedder=WordEmbedder(), job_token="job-token", chain=chain)
    yield TestClient(app), clock, mem, KeyRing(keys)
    app.state.close()


def rows(mem):
    return [json.loads(line) for seg in sorted((mem / "audit").glob("audit-*.jsonl")) for line in seg.read_text().splitlines()]


def test_a_forget_is_one_verified_chain_row_and_no_jsonl(chained):
    from tests.test_memory import save
    c, clock, mem, keys = chained
    assert save(c, CALL, "caller: my dog is called Rex").status_code == 200
    assert result(c, claim(c).json(), [{"op": "add", "text": "Has a dog called Rex"}]).json()["applied"] == 1
    assert c.delete("/customers/C1001/memory", headers=STAFF).status_code == 200
    got = [r for r in rows(mem) if r["action"].startswith("memory.")]
    assert [r["action"] for r in got] == ["memory.fact_add", "memory.forget_customer"]
    assert got[-1]["customer"] == "C1001" and got[-1]["count"] >= 1 and got[-1]["reason"] == "forgotten"
    assert "Rex" not in json.dumps(got)
    assert verify_dir(mem / "audit", keys).ok
    assert not (mem / "audit.jsonl").exists()


def test_the_restore_reads_the_chain_and_the_legacy_file(chained, tmp_path):
    c, clock, mem, _ = chained
    clock.t += timedelta(days=1)
    assert c.delete("/customers/C1001/memory", headers=STAFF).status_code == 200
    _, forgets, staff = backup_store.read_ledger(mem / "audit")
    assert set(forgets) == set(staff) == {"C1001"}
    legacy = tmp_path / "audit.jsonl"
    legacy.write_text(json.dumps({"ts": "2026-11-01T00:00:00+00:00", "action": "forget_call", "customer_id": "C1002"}) + "\n")
    _, old, _ = backup_store.read_ledger(legacy)
    assert set(old) == {"C1002"}
