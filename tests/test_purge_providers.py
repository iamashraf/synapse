"""The purge engine against the replies the real providers give (open.md), not the host's own: stamps ending in +00:00 or with a fraction, a dry run with no caches,
a withdrawn record with no hash, a purge that is already held, a retained edition. Neutral content (a runbook)."""
import logging

import pytest
from ingest_fakes import err
from purge_fakes import PURGE, PurgeFake
from purge_harness import PurgeHarness
from test_ingest_retain_engine import RETAIN, edition

from synapse.knowledge.ground.ingest_wire import Doc
from synapse.knowledge.ground.purge_client import PurgeClient
from synapse.knowledge.sync.desired import Want
from synapse.knowledge.sync.plan import Action
from synapse.knowledge.sync.purge import PurgeRefused
from synapse.knowledge.sync.purge_ledger import COMPLETE, FAILED, HOST, PENDING
from synapse.knowledge.sync.purge_run import REAPPEAR_S, UNSEEN_SHA

BODY = "The runbook step is to restart the queue worker twice."
URL = "/v1/documents/runbook-v1"


def make(tmp_path, *fakes):
    h = PurgeHarness(tmp_path, *fakes)
    h.withdrawn_doc("runbook-v1", body=BODY)
    return h


def request(h, id="runbook-v1", rid="pr-00000001", reason="retention"):
    return h.purge.request(id, rid, reason, "owner", "aud-1")


def provider_row(h, id="runbook-v1", name="p0"):
    return next(r for r in h.ledger.rows(doc_id=id) if r.provider == name)


def results(h, name="p0"):
    return [e["result"] for e in h.ledger.events("runbook-v1") if e["provider"] == name]


@pytest.mark.parametrize("stamp", ["offset", "fraction"])
def test_citetrail_and_citemind_stamps_finish_a_purge_instead_of_retrying_for_ever(tmp_path, stamp):
    fake = PurgeFake(stamp=stamp)
    h = make(tmp_path, fake)
    request(h)
    row = provider_row(h)
    assert row.state == COMPLETE and row.purged_at.endswith("Z") and len(fake.purge_bodies) == 1
    h.now[0] += REAPPEAR_S
    h.purge.tick()   # the GET 410 carries the same stamp: the verify path reads it too
    assert provider_row(h).state == COMPLETE
    h.close()
    fake.close()


def test_citetrails_dry_run_with_no_caches_is_ready(tmp_path):
    fake = PurgeFake(omit_caches=True)
    h = make(tmp_path, fake)
    out = h.purge.dry_run("runbook-v1", "retention")
    assert out["ready"] and out["providers"][0]["caches"] == [] and "error" not in out["providers"][0]
    h.close()
    fake.close()


def test_citesearchs_tombstone_with_no_hash_is_purged_with_the_zero_hash_and_the_audit_says_it_was_not_checked(tmp_path, caplog):
    fake = PurgeFake(hashless=True)
    h = make(tmp_path, fake)
    with caplog.at_level(logging.WARNING, logger="synapse.knowledge.sync"):
        request(h)
    assert provider_row(h).state == COMPLETE and fake.purge_bodies[-1]["expected_record_sha256"] == UNSEEN_SHA
    assert results(h)[:2] == ["requested", "sha_unchecked"]   # the request is on the record, and so is the fact that no hash was checked
    h.close()
    fake.close()


def test_a_hashless_record_never_blocks_the_other_providers_of_the_route(tmp_path):
    a, b = PurgeFake(hashless=True), PurgeFake()
    h = make(tmp_path, a, b)
    request(h)
    assert {r.provider: r.state for r in h.ledger.rows(doc_id="runbook-v1")} == {"p0": COMPLETE, "p1": COMPLETE, HOST: COMPLETE}
    h.close()
    a.close()
    b.close()


def test_a_purge_that_the_provider_already_holds_then_comes_back_is_purged_again_with_the_record_it_now_shows(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    sha = fake.tombstones["runbook-v1"]["record_sha256"]
    PurgeClient(fake.url, PURGE, timeout_s=1.0).purge("runbook-v1", purge_request_id="other-req-1", expected_record_sha256=sha, reason="retention", dry_run=False,
                                                      audit_id="a", approved_by="o")   # purged before this ledger existed
    request(h)
    assert provider_row(h).state == COMPLETE and provider_row(h).expected_sha == "" and len(fake.purge_bodies) == 1   # nothing was sent: the provider's receipt is the proof
    rec = {"revision": 1, "content_sha256": "1" * 64, "record_sha256": "b" * 64, "labels": ["public"]}
    fake.restore_live("runbook-v1", rec)   # a backup restore: live again, under a record this host never saw
    h.now[0] += REAPPEAR_S
    h.purge.tick()
    assert provider_row(h).code == "reappeared" and provider_row(h).expected_sha == ""
    h.now[0] += 120
    h.purge.tick()   # live: refused, tried again soon
    assert provider_row(h).state == FAILED and provider_row(h).code == "current_edition"
    h.tick()   # the reconciler withdraws it again
    h.now[0] += 120
    h.purge.tick()
    assert provider_row(h).state == COMPLETE and fake.purge_bodies[-1]["expected_record_sha256"] == "b" * 64   # read again, not the hash from the first request
    h.close()
    fake.close()


def test_a_provider_that_lost_its_tombstone_is_purged_again_at_once_with_the_zero_hash_and_an_error_is_logged(tmp_path, caplog):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    request(h)
    fake.purged.pop("runbook-v1")
    fake.tombstones.pop("runbook-v1")   # a 404 now
    h.now[0] += REAPPEAR_S
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        h.purge.tick()
    assert "result=unknown_after_purge" in caplog.text and provider_row(h).state == PENDING
    h.purge.tick()
    assert provider_row(h).state == COMPLETE and fake.purge_bodies[-1]["expected_record_sha256"] == UNSEEN_SHA
    h.close()
    fake.close()


@pytest.mark.parametrize("again", ["purged", "conflict"])
def test_a_purge_held_under_another_request_is_adopted_not_failed_for_ever(tmp_path, again, caplog):
    fake = PurgeFake(again=again)
    h = make(tmp_path, fake)
    sha = fake.tombstones["runbook-v1"]["record_sha256"]
    h.ledger.add("runbook-v1", "pr-00000001", "retention", "owner", "aud-1", {"p0": (sha, PENDING, "")})   # read before the other request landed
    PurgeClient(fake.url, PURGE, timeout_s=1.0).purge("runbook-v1", purge_request_id="other-req-1", expected_record_sha256=sha, reason="retention", dry_run=False,
                                                      audit_id="a", approved_by="o")
    with caplog.at_level(logging.WARNING, logger="synapse.knowledge.sync"):
        h.purge.tick()
    assert provider_row(h).state == COMPLETE and "adopting its receipt" in caplog.text
    h.close()
    fake.close()


def test_a_provider_that_cannot_be_read_at_the_request_is_read_at_the_first_pass_and_holds_nobody(tmp_path):
    a, b = PurgeFake(), PurgeFake()
    h = make(tmp_path, a, b)
    a.fault("GET", URL, err(503, "unavailable"), times=1)
    a.fault("POST", URL + "/purge", err(503, "unavailable"), times=1)
    out = request(h)
    assert {p["provider"]: p["state"] for p in out["providers"]} == {"p0": PENDING, "p1": COMPLETE} and out["purged"]
    assert "unread" in results(h)
    h.now[0] += 600
    h.purge.tick()
    assert provider_row(h).state == COMPLETE and a.purge_bodies[-1]["expected_record_sha256"] == a.tombstones["runbook-v1"]["record_sha256"]
    h.close()
    a.close()
    b.close()


def test_a_dry_run_shows_the_provider_that_cannot_be_read_and_is_not_ready(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    fake.fault("GET", URL, err(503, "unavailable"), times=1)
    out = h.purge.dry_run("runbook-v1", "retention")
    assert not out["ready"] and out["providers"][0]["error"] == "provider_unreachable"
    h.close()
    fake.close()


def test_a_provider_that_shows_the_document_live_is_refused_before_anything_changes(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    fake.restore_live("runbook-v1", {"revision": 1, "content_sha256": "1" * 64, "record_sha256": "b" * 64, "labels": ["public"]})
    with pytest.raises(PurgeRefused) as e:
        request(h)
    assert e.value.code == "not_withdrawn_remote" and not h.ledger.purged("runbook-v1")
    h.close()
    fake.close()


@pytest.mark.parametrize("flavour", [{}, {"hashless": True}, {"stamp": "fraction", "again": "first"}])
def test_a_retained_superseded_edition_is_purged_and_its_edition_stays(tmp_path, flavour):
    fake = PurgeFake(caps={"supports": {**RETAIN["supports"], "purge": True}}, **flavour)
    h = PurgeHarness(tmp_path, fake)
    edition(h)
    h.tick()
    assert fake.docs["runbook-v1"]["superseded_by"] == "runbook-v2"   # history: indexed, linked, never tombstoned
    out = request(h)
    assert out["providers"][0]["state"] == COMPLETE and "runbook-v1" in fake.purged and "runbook-v2" in fake.docs
    calls = len(fake.log)
    h.tick()
    h.purge.tick()
    assert not [c for c in fake.log[calls:] if c[0] in ("PUT", "DELETE")]   # the reconciler leaves it alone
    assert fake.docs["runbook-v2"]["supersedes"] == ["runbook-v1"]
    h.close()
    fake.close()


def test_the_put_of_a_purged_id_is_a_conflict_for_a_person_not_a_retry_for_ever(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    request(h)
    want = Want("runbook-v1", "put", Doc("runbook-v1", "# Runbook\n\nRestart.\n", ("public",), "2026-01-01"))
    assert h.engine.sender.send(h.providers["p0"], want, Action("runbook-v1", "put", None, "missing")) == "conflict"
    h.close()
    fake.close()


def test_an_orphaned_retained_edition_is_purged_though_its_sync_row_is_a_conflict(tmp_path):
    fake = PurgeFake(caps={"supports": {**RETAIN["supports"], "purge": True}})
    h = PurgeHarness(tmp_path, fake)
    edition(h)
    h.tick()
    h.withdraw("runbook-v2")   # the edition that kept v1 is withdrawn: v1 is orphaned history, the sync row says conflict, and the docs name a purge for it
    h.commit(["runbook-v2"])
    h.tick()
    assert h.row("runbook-v1").state != "synced"
    out = request(h)
    assert out["providers"][0]["state"] == COMPLETE and "runbook-v1" in fake.purged
    h.close()
    fake.close()


def test_a_replaced_edition_the_provider_still_serves_as_current_is_supersede_pending_not_live(tmp_path):
    fake = PurgeFake()
    h = PurgeHarness(tmp_path, fake)
    h.approve("runbook-v1", body=BODY)
    h.commit(["runbook-v1"])
    h.withdraw("runbook-v1", edition="runbook-v2")   # replaced here, and the edition's PUT has not reached the provider
    with pytest.raises(PurgeRefused) as e:
        request(h)
    assert e.value.code == "supersede_pending" and not h.ledger.purged("runbook-v1")
    h.close()
    fake.close()
