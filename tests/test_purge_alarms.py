"""The purge engine's timing and its alarms: how often a hidden-backups purge is read, what a Retry-After means, the overdue alarm at the provider's own window,
a provider whose capabilities are not loaded, and the status the console reads."""
import logging

import pytest
from ingest_fakes import IngestFake, Reply, err
from purge_fakes import PurgeFake
from purge_harness import PurgeHarness

from synapse.knowledge.sync.purge import PurgeEngine, PurgeRefused
from synapse.knowledge.sync.purge_ledger import COMPLETE, PENDING, VERIFIED
from synapse.knowledge.sync.purge_run import (
    OVERDUE_GRACE_S,
    REAPPEAR_S,
    VERIFIED_POLL_S,
)

BODY = "The runbook step is to restart the queue worker twice."
URL = "/v1/documents/runbook-v1"
DAY = 86400.0


def make(tmp_path, *fakes):
    h = PurgeHarness(tmp_path, *fakes)
    h.withdrawn_doc("runbook-v1", body=BODY)
    return h


def request(h, id="runbook-v1", rid="pr-00000001"):
    return h.purge.request(id, rid, "retention", "owner", "aud-1")


def provider_row(h, name="p0", id="runbook-v1"):
    return next(r for r in h.ledger.rows(doc_id=id) if r.provider == name)


def test_a_purge_waiting_only_for_its_backups_is_read_hourly_not_every_pass_and_completes_when_they_go(tmp_path):
    fake = PurgeFake(backups=True)
    h = make(tmp_path, fake)
    assert request(h)["providers"][0]["state"] == VERIFIED
    gets = len(fake.calls("GET"))
    for _ in range(100):   # fifty minutes of 30 s passes
        h.now[0] += 30
        h.purge.tick()
    assert len(fake.calls("GET")) == gets and len(h.ledger.events("runbook-v1")) == 4   # no event for a look that found nothing new
    fake.advance()
    h.now[0] += VERIFIED_POLL_S
    h.purge.tick()
    assert provider_row(h).state == COMPLETE and len(fake.calls("GET")) == gets + 1
    h.close()
    fake.close()


def test_a_purge_with_a_store_still_hidden_other_than_the_backups_is_read_every_pass(tmp_path):
    fake = PurgeFake(slow=True)
    h = make(tmp_path, fake)
    request(h)
    gets = len(fake.calls("GET"))
    for _ in range(3):
        h.purge.tick()
    assert len(fake.calls("GET")) == gets + 3
    h.close()
    fake.close()


def test_a_retry_after_is_a_floor_and_a_wait_is_never_shorter_than_it(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    fake.fault("POST", URL + "/purge", Reply(503, {"error": "unavailable"}, {"Retry-After": "120"}), times=1)
    request(h)
    assert provider_row(h).next_at - h.now[0] >= 120
    h.close()
    fake.close()


def test_a_provider_whose_capabilities_are_not_loaded_is_refused_at_the_request_and_skipped_in_the_pass(tmp_path):
    a, b = PurgeFake(), PurgeFake()
    h = make(tmp_path, a, b)
    b.fault("POST", URL + "/purge", err(503, "unavailable"), times=1)
    request(h)
    assert provider_row(h, "p1").state == PENDING
    h.providers["p0"].caps = None   # the knowledge service restarted while p0 was down
    h.now[0] += 600
    h.purge.tick()   # p0 is first in the pass: it is skipped, p1 still goes on
    assert provider_row(h, "p1").state == COMPLETE
    assert h.purge.status("runbook-v1")["manual"] == []
    h.close()
    a.close()
    b.close()


def test_a_request_and_a_dry_run_with_unknown_capabilities_are_provider_unreachable_not_a_crash_or_a_manual_step(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    h.providers["p0"].caps = None
    for call in (lambda: h.purge.dry_run("runbook-v1", "retention"), lambda: request(h)):
        with pytest.raises(PurgeRefused) as e:
            call()
        assert e.value.code == "provider_unreachable"
    assert not h.ledger.purged("runbook-v1") and h.purge.status("runbook-v1")["purged"] is False
    h.close()
    fake.close()


def overdue_logs(caplog):
    return [r for r in caplog.records if "result=overdue" in r.getMessage()]


def test_the_overdue_alarm_waits_for_the_providers_own_window_fires_once_and_not_again_after_a_restart(tmp_path, caplog):
    fake = PurgeFake(slow=True)   # purge_complete_days is 35: the provider's own window
    h = make(tmp_path, fake)
    request(h)
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        h.now[0] += 34 * DAY
        h.purge.tick()
        assert not overdue_logs(caplog) and h.purge.status("runbook-v1")["providers"][0]["overdue"] is False
        h.now[0] += 2 * DAY
        h.purge.tick()
        h.purge.tick()
        assert len(overdue_logs(caplog)) == 1 and h.purge.status("runbook-v1")["providers"][0]["overdue"] is True
        again = PurgeEngine(h.store, h.engine, h.clients, h.ledger, clock=lambda: h.now[0])   # a restart: only the ledger is left
        again.tick()
        assert len(overdue_logs(caplog)) == 1
    fake.advance()
    h.purge.tick()
    assert provider_row(h).state == COMPLETE and h.purge.status("runbook-v1")["providers"][0]["overdue"] is False
    h.close()
    fake.close()


def test_a_provider_that_declares_no_wait_is_alarmed_only_after_the_grace(tmp_path, caplog):
    fake = PurgeFake(slow=True, caps={"limits": {**PurgeFake().caps["limits"], "purge_complete_days": 0}})
    h = make(tmp_path, fake)
    request(h)
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        h.now[0] += OVERDUE_GRACE_S - 1
        h.purge.tick()
        assert not overdue_logs(caplog)
        h.now[0] += 2
        h.purge.tick()
        assert len(overdue_logs(caplog)) == 1
    h.close()
    fake.close()


def test_the_status_names_the_request_time_per_provider_overdue_and_the_manual_steps(tmp_path):
    plain, fake = IngestFake(), PurgeFake()
    h = make(tmp_path, plain, fake)
    out = request(h)
    assert set(out) == {"id", "purged", "purge_request_id", "reason", "requested_at", "providers", "manual", "replayed"} and out["requested_at"].endswith("Z")
    assert out["manual"] == ["p0"] and [p["provider"] for p in out["providers"]] == ["p1"]
    assert set(out["providers"][0]) == {"provider", "state", "code", "stores", "backups_expire_on", "overdue"}
    assert {r.provider: r.state for r in h.ledger.rows(doc_id="runbook-v1")}["p0"] == "manual"
    h.close()
    plain.close()
    fake.close()


def test_the_credential_alert_is_reported_again_after_a_good_call_in_between(tmp_path, caplog):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    h.withdrawn_doc("runbook-v2", body=BODY)
    refused = Reply(403, {"error": "forbidden"})
    fake.fault("POST", URL + "/purge", refused, times=1)
    fake.fault("POST", "/v1/documents/runbook-v2/purge", refused, times=1)
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        request(h)
        h.now[0] += 600
        h.purge.tick()   # the good call that clears the alert
        request(h, "runbook-v2", "pr-00000002")
    assert len([r for r in caplog.records if "refused our purge credentials" in r.getMessage()]) == 2
    h.close()
    fake.close()


def test_a_row_whose_provider_has_no_purge_client_any_more_is_reported_once(tmp_path, caplog):
    fake = PurgeFake(slow=True)
    h = make(tmp_path, fake)
    request(h)
    h.purge.clients.clear()
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        h.purge.tick()
        h.purge.tick()
    assert len([r for r in caplog.records if "result=no_client" in r.getMessage()]) == 1
    h.close()
    fake.close()


def test_a_read_back_never_sets_the_providers_index_version_back(tmp_path):
    fake = PurgeFake(slow=True)
    h = make(tmp_path, fake)
    request(h)
    h.providers["p0"].index_version = "iv-90"   # an ingest moved it on after the purge
    fake.advance()
    h.now[0] += REAPPEAR_S
    h.purge.tick()
    assert provider_row(h).state == COMPLETE and h.providers["p0"].index_version == "iv-90"
    h.close()
    fake.close()
