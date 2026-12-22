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
from synapse.console.documents_sync import ACTOR, Drain, drain_once
from synapse.knowledge.sync.chain import GENESIS, chain_hash


def event(seq, result="delivered", op="put", **kw):
    return {"seq": seq, "ts": "2026-12-22T10:00:00Z", "doc_id": "wire-fees", "provider": "citetrail", "op": op, "result": result, "code": "", "sha": "b" * 16,
            "index_version": f"v{seq}", "withdrawn_index_version": ""} | kw


class Knowledge:
    def __init__(self, events):
        prev = GENESIS
        for e in events:   # the service's chain: each event carries the hash that links it to the one before
            e["hash"] = prev = chain_hash(prev, e)
        self.events, self.acks, self.fail_ack = events, [], False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            acked = self.acks[-1] if self.acks else 0
            prev = next((e["hash"] for e in self.events if e["seq"] == acked), GENESIS)
            return httpx.Response(200, json={"events": [e for e in self.events if e["seq"] > acked], "prev_seq": acked, "prev_hash": prev})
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


def drain(k, audit, state=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(k.handler), base_url="http://k") as c:
            return await drain_once(c, audit, state)
    return asyncio.run(go())


def test_each_terminal_outcome_is_a_row_that_says_which_provider_and_which_version():
    k = Knowledge([event(1), event(2, "withdrawn_verified", "delete", withdrawn_index_version="v7"), event(3, "failed", code="too_large")])
    a = Audit()
    assert drain(k, a) == 3 and k.acks == [3]
    assert [(r[0], r[1], r[3], r[4]) for r in a.rows] == [(ACTOR, "document.sync", "success", "synced"), (ACTOR, "document.sync", "success", "withdrawn"),
                                                          (ACTOR, "document.sync", "failure", "sync_failed")]
    assert a.rows[1][2] == f"document:wire-fees:citetrail:delete:{'b' * 16}:v7:2:{k.events[1]['hash'][:16]}"   # when a withdrawal reached the provider is the row's own timestamp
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
    assert json.loads((tmp_path / "console" / "documents-sync-anchor.json").read_text())["last"][0] == 2   # kept across a restart


def test_a_gap_in_the_numbers_stops_the_drain_with_no_rows_no_ack_a_loud_log_and_a_broken_state(caplog):
    k = Knowledge([event(1), event(2), event(3)])
    del k.events[1]   # a row deleted from the log
    a, state = Audit(), Drain()
    assert drain(k, a, state) == 0 and a.rows == [] and k.acks == []
    assert state.broken and state.state == "broken"
    assert any(r.levelname == "ERROR" and "documents_sync_log_broken" in r.getMessage() for r in caplog.records)


def test_a_rewritten_event_breaks_the_link_and_the_drain_stays_stopped():
    k = Knowledge([event(1), event(2)])
    k.events[0]["doc_id"] = "other-doc"   # changed after it was chained
    a, state = Audit(), Drain()
    assert drain(k, a, state) == 0 and state.broken
    k.events[0]["doc_id"] = "wire-fees"   # put back: the drain still refuses until the console restarts
    assert drain(k, a, state) == 0 and a.rows == [] and k.acks == []


def test_a_log_that_no_longer_continues_from_the_last_acknowledged_event_is_broken():
    k = Knowledge([event(1), event(2), event(3)])
    state = Drain()
    k.events = k.events[:2]
    assert drain(k, Audit(), state) == 2 and state.last == (2, k.events[1]["hash"])
    k.events = Knowledge([event(1), event(2, doc_id="forged"), event(3)]).events   # the acknowledged rows were rewritten and the chain rebuilt
    k.acks = [2]
    assert drain(k, Audit(), state) == 0 and state.broken


def test_a_healthy_log_keeps_the_state_ok_across_passes():
    k = Knowledge([event(1), event(2)])
    state = Drain()
    assert drain(k, Audit(), state) == 2
    assert state.state == "ok" and not state.broken


def test_a_lost_ack_answer_is_not_mistaken_for_a_rewrite():
    k = Knowledge([event(1), event(2), event(3)])
    k.events, rest = k.events[:1], k.events[1:]
    state = Drain()
    assert drain(k, Audit(), state) == 1 and state.last is not None   # an earlier pass anchored the console on event 1
    k.events += rest
    k.fail_ack = True   # the service applies the ack, the answer is a 500
    with pytest.raises(httpx.HTTPStatusError):
        drain(k, Audit(), state)
    k.fail_ack = False
    assert drain(k, Audit(), state) == 0 and not state.broken   # nothing left to write, and no false alarm


def test_after_a_restart_the_first_batch_must_link_to_the_last_verified_event(tmp_path):
    path = tmp_path / "anchor.json"
    k = Knowledge([event(1), event(2), event(3)])
    k.events, rest = k.events[:2], k.events[2:]
    assert drain(k, Audit(), Drain(path)) == 2   # the console writes rows 1 and 2, then "restarts"
    assert path.exists() and oct(path.stat().st_mode & 0o777) == "0o600"
    k.events += rest
    restarted = Drain(path)
    assert restarted.last == (2, k.events[1]["hash"])
    assert drain(k, Audit(), restarted) == 1 and not restarted.broken   # an honest log continues


def test_a_head_rewritten_while_the_console_was_down_is_refused_after_the_restart(tmp_path):
    path = tmp_path / "anchor.json"
    k = Knowledge([event(1), event(2)])
    assert drain(k, Audit(), Drain(path)) == 2
    forged = Knowledge([event(1), event(2, doc_id="forged"), event(3)])   # the whole chain rebuilt, event 2 changed, one more appended
    forged.acks = [2]
    restarted, a = Drain(path), Audit()
    assert drain(forged, a, restarted) == 0 and restarted.broken and a.rows == [] and forged.acks == [2]


def test_an_unreadable_anchor_file_is_refused_not_trusted(tmp_path, caplog):
    path = tmp_path / "anchor.json"
    path.write_text("{not json")
    d = Drain(path)
    assert d.broken and any("documents_sync_anchor_unreadable" in r.getMessage() for r in caplog.records)


def test_a_lost_ack_answer_is_not_a_rewrite_after_a_restart_either(tmp_path):
    path = tmp_path / "anchor.json"
    k = Knowledge([event(1), event(2), event(3)])
    k.events, rest = k.events[:1], k.events[1:]
    assert drain(k, Audit(), Drain(path)) == 1
    k.events += rest
    k.fail_ack = True   # the service applies the ack up to 3, the answer is a 500, and then the console restarts
    with pytest.raises(httpx.HTTPStatusError):
        drain(k, Audit(), Drain(path))
    k.fail_ack = False
    restarted = Drain(path)
    assert drain(k, Audit(), restarted) == 0 and not restarted.broken
