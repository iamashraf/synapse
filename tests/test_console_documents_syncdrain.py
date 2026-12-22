"""The console's drain of the knowledge service's sync log: each terminal outcome becomes one document.sync audit row, nothing is acknowledged
that was not written, and the rows carry ids, hashes and versions only."""
import asyncio
import json
import time

import httpx
import pytest
from console_fixtures import Clock
from fastapi.testclient import TestClient

from synapse.console.app import create_app
from synapse.console.audit import REASONS
from synapse.console.documents_api import DocumentsConfig
from synapse.console.documents_sync import ACTOR, drain_once

H = "a" * 64


def event(seq, result="delivered", op="put", **kw):
    return {"seq": seq, "ts": "2026-12-22T10:00:00Z", "doc_id": "wire-fees", "provider": "citetrail", "op": op, "result": result, "code": "", "sha": "b" * 16,
            "index_version": f"v{seq}", "withdrawn_index_version": "", "hash": H} | kw


class Knowledge:
    def __init__(self, events):
        self.events, self.acks, self.fail_ack = events, [], False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"events": [e for e in self.events if e["seq"] > (self.acks[-1] if self.acks else 0)]})
        self.acks.append(json.loads(request.content)["upto"])
        return httpx.Response(500 if self.fail_ack else 200, json={})


class Audit:
    def __init__(self, fail_at=None):
        self.rows, self.fail_at = [], fail_at

    def write(self, actor, action, resource, outcome, call_id=None, reason=None, role=None, known=frozenset()):
        if self.fail_at is not None and len(self.rows) == self.fail_at:
            raise OSError("disk")
        assert reason in REASONS
        self.rows.append((actor, action, resource, outcome, reason))


def drain(k, audit):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(k.handler), base_url="http://k") as c:
            return await drain_once(c, audit)
    return asyncio.run(go())


def test_each_terminal_outcome_is_a_row_that_says_which_provider_and_which_version():
    k = Knowledge([event(1), event(2, "withdrawn_verified", "delete", withdrawn_index_version="v7"), event(3, "failed", code="too_large")])
    a = Audit()
    assert drain(k, a) == 3 and k.acks == [3]
    assert [(r[0], r[1], r[3], r[4]) for r in a.rows] == [(ACTOR, "document.sync", "success", "synced"), (ACTOR, "document.sync", "success", "withdrawn"),
                                                          (ACTOR, "document.sync", "failure", "sync_failed")]
    assert a.rows[1][2] == f"document:wire-fees:citetrail:delete:{'b' * 16}:v7:2:{'a' * 16}"   # when a withdrawal reached the provider is the row's own timestamp
    assert drain(k, a) == 0   # acknowledged: nothing is written twice


def test_a_row_that_cannot_be_written_stops_the_drain_and_acknowledges_only_what_was_written():
    k = Knowledge([event(1), event(2), event(3)])
    a = Audit(fail_at=2)
    with pytest.raises(OSError):
        drain(k, a)
    assert len(a.rows) == 2 and k.acks == [2]
    assert drain(k, Audit()) == 1   # the next drain starts at the third


def test_nothing_is_acknowledged_when_the_first_row_fails():
    k = Knowledge([event(1)])
    with pytest.raises(OSError):
        drain(k, Audit(fail_at=0))
    assert k.acks == []


@pytest.mark.parametrize("bad", [{"events": [event(1, result="mystery")]}, {"events": [event(1, doc_id="Bad Id")]}, {"events": [event(1, provider="p;drop")]},
                                 {"events": "no"}, {"nope": []}])
def test_a_log_that_breaks_the_shape_writes_nothing_and_acknowledges_nothing(bad):
    k = Knowledge([])
    k.handler = lambda request: httpx.Response(200, json=bad) if request.method == "GET" else httpx.Response(200, json={})
    a = Audit()
    assert drain(k, a) == 0 and a.rows == []


def test_the_running_console_drains_the_log_into_the_real_audit_file_and_acknowledges(tmp_path):
    """The lifespan starts the drain; the row goes through the real JsonlAudit (closed reasons, fsync), with the long resource string."""
    k = Knowledge([event(1), event(2, "withdrawn_verified", "delete", withdrawn_index_version="v7")])
    client = httpx.AsyncClient(base_url="http://k", transport=httpx.MockTransport(k.handler))
    app = create_app(data_dir=tmp_path / "console", clock=Clock(), documents=DocumentsConfig(client=client))
    audit_file = tmp_path / "console" / "audit.jsonl"
    with TestClient(app):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (k.acks and audit_file.exists()):
            time.sleep(0.05)
    rows = [json.loads(line) for line in audit_file.read_text().splitlines()]
    sync = [r for r in rows if r["action"] == "document.sync"]
    assert [(r["actor"], r["outcome"], r["reason"]) for r in sync] == [(ACTOR, "success", "synced"), (ACTOR, "success", "withdrawn")]
    assert sync[1]["resource"].startswith("document:wire-fees:citetrail:delete:") and ":v7:2:" in sync[1]["resource"]
    assert k.acks == [2]
