"""Contract v0.4 retain end to end: the engine, a fake provider that keeps superseded editions, runbook v1 and v2 (neutral content)."""
import json

import pytest
from ingest_fakes import IngestFake
from ingest_harness import Harness

from synapse.knowledge.sync.outbox import CONFLICT, SYNCED

RETAIN = {"supports": {"ingest": True, "ingest_async": False, "include_superseded": True, "supersedes_mode": "retain"}}


@pytest.fixture
def fake():
    f = IngestFake(caps=RETAIN)
    yield f
    f.close()


@pytest.fixture
def h(tmp_path, fake):
    x = Harness(tmp_path, fake)
    yield x
    x.close()


def edition(h):
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    h.store.withdrawn.joinpath("runbook-v1.withdrawn.json").touch()
    h.commit(["runbook-v1", "runbook-v2"])


def test_the_new_edition_goes_plain_first_then_with_its_history_and_the_old_one_is_never_deleted(h, fake):
    edition(h)
    assert not any(c[0] == "DELETE" for c in fake.calls())
    assert fake.docs["runbook-v1"]["superseded_by"] == "runbook-v2" and "runbook-v1" not in fake.tombstones
    sent = [json.loads(c[3]) for c in fake.calls("PUT", "/v1/documents/runbook-v2") if "dry_run" not in c[1]]
    assert [("supersedes" in b, b.get("keep_superseded")) for b in sent] == [(False, None), (True, True)] and [b.get("revision") for b in sent] == [None, 2]
    assert h.row("runbook-v2").state == SYNCED and fake.docs["runbook-v2"]["supersedes"] == ["runbook-v1"]
    h.tick()   # the next pass sees the old edition linked, and marks it in step
    assert h.row("runbook-v1").state == SYNCED and h.engine.status()["runbook-v1"].state == "synced"
    assert not any(c[0] == "DELETE" for c in fake.calls())


def test_a_successor_with_fewer_readers_deletes_and_tombstones_nothing_and_the_old_edition_is_a_conflict(h, fake):
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v2", aud="verified", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    h.commit(["runbook-v1", "runbook-v2"])
    h.tick()
    assert not any(c[0] == "DELETE" for c in fake.calls()) and not fake.tombstones
    assert "runbook-v1" in fake.docs and "superseded_by" not in fake.docs["runbook-v1"]   # exactly as it was
    assert "supersedes" not in json.loads(fake.calls("PUT", "/v1/documents/runbook-v2")[-1][3])   # no retain PUT
    assert h.row("runbook-v1").state == CONFLICT and h.row("runbook-v1").code == "retain_labels_narrowed"
    assert h.engine.status()["runbook-v1"].state == "failed"


def test_a_provider_that_does_not_retain_still_tombstones_the_old_edition(tmp_path):
    f = IngestFake()
    h = Harness(tmp_path, f)
    edition(h)
    assert "runbook-v1" in f.tombstones
    h.close()
    f.close()
