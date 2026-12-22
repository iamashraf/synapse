"""The document routes with the sync engine: approve and withdraw reach the provider, a provider that is down never undoes an approval, a draft a
provider would refuse is turned away, and a crash between the local commit and the outbox loses nothing."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from ingest_fakes import IngestFake, err
from ingest_harness import FM, Harness
from test_knowledge_documents import GOOD, READ, TOKEN, Peer, State, b64

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.redteam.ground_fakes import count_words
from synapse.tls.asgi import PolicyMiddleware
from synapse.tls.policies import KNOWLEDGE


@pytest.fixture
def fake():
    f = IngestFake()
    yield f
    f.close()


class Service:
    def __init__(self, tmp_path, fake, **kw):
        self.h = Harness(tmp_path, fake, **kw)
        self.app = create_app(self.h.router, count_words, callstate=State(), read_token=READ, write_token=TOKEN, docstore=self.h.store, sync=self.h.engine,
                              answer_log=AnswerLog(tmp_path / "a.db"))
        self.guarded = PolicyMiddleware(self.app, KNOWLEDGE)

    def call(self, method, path, body=None):
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=Peer(self.guarded, "console")), base_url="http://k") as c:
                return await c.request(method, path, headers={"Authorization": f"Bearer {TOKEN}"}, **({"json": body} if body is not None else {}))
        return asyncio.run(go())

    def upload(self, name="wire-fees.md", content=GOOD, audience="public"):
        return self.call("POST", "/documents", {"filename": name, "content_b64": b64(content), "audience": audience, "tags": []})

    def approve(self, id="wire-fees", **kw):
        return self.call("POST", f"/documents/{id}/approve", {"approved_by": "gov-team", **kw})

    def withdraw(self, id="wire-fees"):
        return self.call("POST", f"/documents/{id}/withdraw", {"withdrawn_by": "gov-team"})


@pytest.fixture
def svc(tmp_path, fake):
    s = Service(tmp_path, fake)
    yield s
    s.h.close()


def test_upload_approve_withdraw_reach_the_provider_and_each_answer_carries_its_sync(svc, fake):
    up = svc.upload()
    assert up.status_code == 200 and up.json()["sync"]["state"] == "none" and fake.docs == {}   # a draft is never sent
    ok = svc.approve()
    assert ok.status_code == 200 and ok.json()["sync"] == {"state": "synced", "providers": [{"provider": "p0", "state": "synced", "code": None, "index_version": "v1"}]}
    assert fake.docs["wire-fees"]["labels"] == ["public"] and fake.docs["wire-fees"]["text"].startswith("# Wire fees")
    out = svc.withdraw()
    assert out.status_code == 200 and out.json()["sync"]["state"] == "synced" and out.json()["sync"]["providers"][0]["index_version"] == "v2"
    assert "wire-fees" in fake.tombstones and svc.app is not None


def test_a_provider_that_is_down_never_undoes_an_approval(svc, fake):
    svc.upload()
    fake.fault("PUT", "/v1/documents/wire-fees", err(503, "unavailable"))
    r = svc.approve()
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["sync"]["state"] == "pending"
    assert r.json()["sync"]["providers"][0]["code"] == "unavailable" and (svc.h.store.approved / "wire-fees.md").is_file()
    svc.h.now[0] += 600
    svc.h.tick()
    assert "wire-fees" in fake.docs and svc.call("GET", "/documents/wire-fees").json()["sync"]["state"] == "synced"


def test_the_list_and_the_detail_carry_the_sync_and_the_banks_own_documents_are_not_tracked(svc, fake):
    (svc.h.store.bank / "bank-doc.md").write_text(FM.format(aud="public", extra="", title="Bank", body="The monthly fee is five pounds."), encoding="utf-8")
    svc.upload()
    svc.approve()
    rows = {r["id"]: r for r in svc.call("GET", "/documents").json()["documents"]}
    assert rows["wire-fees"]["sync"]["state"] == "synced" and rows["bank-doc"]["sync"] == {"state": "none", "providers": []}
    assert svc.call("GET", "/documents/wire-fees").json()["sync"]["state"] == "synced"


def test_a_read_only_provider_says_so_and_is_never_written_to(tmp_path, fake):
    s = Service(tmp_path, fake, write=False)
    s.upload()
    r = s.approve()
    assert r.json()["sync"]["state"] == "read_only" and fake.calls() == []
    s.h.close()


def test_a_draft_the_provider_would_refuse_is_turned_away_and_nothing_is_kept(svc, fake):
    fake.fault("PUT", "/v1/documents", err(422, "invalid", "text"))
    r = svc.upload()
    assert r.status_code == 422 and r.json() == {"detail": "provider refused"} and not list(svc.h.store.drafts.glob("*.md"))


def test_a_draft_over_the_providers_size_limit_is_refused_with_its_own_reason(tmp_path):
    f = IngestFake(caps={"limits": {**IngestFake().caps["limits"], "max_document_bytes": 40}})
    s = Service(tmp_path, f)
    r = s.upload()
    assert r.status_code == 422 and r.json() == {"detail": "provider too large"}
    s.h.close()
    f.close()


def test_an_edition_approve_sends_one_put_and_the_old_document_leaves_the_provider(svc, fake):
    svc.upload("fees-2026.md", GOOD.replace("Wire", "Fees").replace("wire", "fees"))
    svc.approve("fees-2026")
    svc.upload("fees-2027.md", GOOD.replace("Wire", "Fees").replace("wire", "fees"))
    r = svc.approve("fees-2027", supersedes="fees-2026")
    assert r.status_code == 200 and r.json()["sync"]["state"] == "synced"
    assert fake.docs["fees-2027"]["supersedes"] == ["fees-2026"] and "fees-2026" in fake.tombstones and "fees-2026" not in fake.docs


def test_a_withdrawn_document_is_filtered_from_search_evidence_from_the_first_request(svc, fake):
    svc.upload()
    svc.approve()
    svc.withdraw()
    assert svc.h.router.withdrawn() == {"wire-fees"}


@pytest.mark.parametrize("step", ["after_commit", "after_note"])
def test_a_crash_between_the_local_commit_and_the_send_loses_nothing(tmp_path, fake, step):
    """The approve dies with os._exit: committed on disk, then nothing noted (or noted and never sent). A fresh process sends it once."""
    h = Harness(tmp_path, fake)
    (h.store.drafts / "wire-fees.md").write_text(FM.format(aud="public", extra="", title="Wire fees", body="A wire costs forty two pounds.").replace("approved_by: gov-team", "approved_by: draft"))
    h.close()
    child = subprocess.run([sys.executable, str(Path(__file__).parent / "ingest_kill.py"), str(tmp_path), step], capture_output=True, timeout=60,
                           env={"PYTHONPATH": str(Path(__file__).parents[1]), "PATH": "/usr/bin:/bin"}, check=False)
    assert child.returncode == 7 and fake.calls("PUT") == []
    h2 = Harness(tmp_path, fake)   # the restart
    assert (h2.store.approved / "wire-fees.md").is_file()
    h2.tick()
    puts = [c for c in fake.calls("PUT")]
    assert len(puts) == 1 and json.loads(puts[0][3])["content_sha256"] == fake.docs["wire-fees"]["content_sha256"] and h2.row("wire-fees").state == "synced"
    h2.tick()
    assert len(fake.calls("PUT")) == 1
    h2.close()
