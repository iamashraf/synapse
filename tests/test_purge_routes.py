"""The knowledge service's purge routes: a dry run changes nothing, a purge shows the document as purged, and the refusals are fixed words."""
import asyncio
import time

import httpx
import pytest
from purge_fakes import PurgeFake
from purge_harness import PurgeHarness
from starlette.testclient import TestClient
from test_knowledge_documents import READ, TOKEN, Peer, State

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.redteam.ground_fakes import count_words
from synapse.tls.asgi import PolicyMiddleware
from synapse.tls.policies import KNOWLEDGE

BODY = {"purge_request_id": "pr-00000001", "reason": "retention", "dry_run": False, "audit_id": "aud-1", "approved_by": "owner"}


@pytest.fixture
def svc(tmp_path):
    fake = PurgeFake()
    h = PurgeHarness(tmp_path, fake)
    h.withdrawn_doc("runbook-v1", body="Restart the queue worker twice.")
    app = create_app(h.router, count_words, callstate=State(), read_token=READ, write_token=TOKEN, docstore=h.store, sync=h.engine, purge=h.purge,
                     answer_log=AnswerLog(tmp_path / "a.db"))
    guarded = PolicyMiddleware(app, KNOWLEDGE)

    def call(method, path, body=None, peer="console"):
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=Peer(guarded, peer)), base_url="http://k") as c:
                return await c.request(method, path, headers={"Authorization": f"Bearer {TOKEN}"}, **({"json": body} if body is not None else {}))
        return asyncio.run(go())
    call.fake, call.h = fake, h
    yield call
    h.close()
    fake.close()


def test_a_dry_run_answers_with_the_counts_and_changes_nothing(svc):
    r = svc("POST", "/documents/runbook-v1/purge", BODY | {"dry_run": True})
    assert r.status_code == 200 and r.json()["ready"] and r.json()["providers"][0]["artifacts"][0] == {"store": "index", "count": 4}
    assert svc("GET", "/documents/runbook-v1").json()["status"] == "withdrawn" and not svc.fake.purged


def test_a_purge_reads_as_purged_in_the_detail_and_the_list_and_keeps_no_text(svc):
    r = svc("POST", "/documents/runbook-v1/purge", BODY)
    assert r.status_code == 200 and r.json()["purged"] and r.json()["providers"][0]["state"] == "complete"
    detail = svc("GET", "/documents/runbook-v1").json()
    assert detail["status"] == "purged" and detail["purged_at"].endswith("Z") and "queue worker" not in str(detail)
    assert [d["status"] for d in svc("GET", "/documents").json()["documents"]] == ["purged"]
    assert svc("GET", "/documents/runbook-v1/purge").json()["purge_request_id"] == "pr-00000001"


def test_the_same_request_id_again_is_answered_as_replayed(svc):
    assert svc("POST", "/documents/runbook-v1/purge", BODY).json()["replayed"] is False
    assert svc("POST", "/documents/runbook-v1/purge", BODY).json()["replayed"] is True


def test_refusals_are_fixed_words(svc):
    svc.h.approve("live-doc")
    svc.h.commit(["live-doc"])
    assert (svc("POST", "/documents/live-doc/purge", BODY).status_code, svc("POST", "/documents/live-doc/purge", BODY).json()) == (409, {"detail": "current"})
    assert svc("POST", "/documents/no-such/purge", BODY).status_code == 404
    assert svc("POST", "/documents/runbook-v1/purge", BODY | {"reason": "because"}).status_code == 422
    assert svc("POST", "/documents/runbook-v1/purge", BODY | {"extra": 1}).status_code == 422
    assert svc("GET", "/documents/runbook-v1/purge").status_code == 404
    svc("POST", "/documents/runbook-v1/purge", BODY)
    assert svc("POST", "/documents/runbook-v1/purge", BODY | {"purge_request_id": "pr-00000002"}).json() == {"detail": "already_purged"}


def test_a_dry_run_needs_no_approval_and_a_real_purge_does(svc):
    only = {"reason": "retention"}
    assert svc("POST", "/documents/runbook-v1/purge", only | {"dry_run": True}).status_code == 200
    assert svc("POST", "/documents/runbook-v1/purge", only).status_code == 422
    assert svc("POST", "/documents/runbook-v1/purge", BODY | {"approved_by": None}).status_code == 422
    assert not svc.fake.purged


def test_the_purge_loop_runs_even_with_no_provider_to_send_to(tmp_path):
    fake = PurgeFake()
    h = PurgeHarness(tmp_path, fake)
    h.purge.clients.clear()   # the host copies of a crashed purge still need finishing
    app = create_app(h.router, count_words, callstate=State(), read_token=READ, write_token=TOKEN, docstore=h.store, sync=h.engine, purge=h.purge,
                     answer_log=AnswerLog(tmp_path / "a.db"))
    with TestClient(app):
        for _ in range(100):
            if h.purge._loop:
                break
            time.sleep(0.05)
        assert h.purge._loop is not None
    h.close()
    fake.close()


def test_only_the_console_may_purge(svc):
    assert svc("POST", "/documents/runbook-v1/purge", BODY, peer="voice-agent").status_code == 403
    assert not svc.fake.purged
