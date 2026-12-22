"""Definition of done for the provider path: limits at the limit and one past it, a canary that no query, document text or
bearer reaches a log line or a span on any outcome, and a connection the provider drops mid-reply."""
import json
import logging
import socket
import threading

import pytest
from fastapi.testclient import TestClient
from test_ground_provider import LABELS, parse, provider, raw, run

from synapse.knowledge.gates import MAX_BODY as SEARCH_MAX_BODY
from synapse.knowledge.ground import mapping
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import MAX_BODY, GroundClient
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.settings import MAX_TOP_K, RetrievalSettings
from synapse.redteam.ground_fakes import (
    CAPS,
    FakeProvider,
    Reply,
    body,
    ev,
    knowledge_app,
)

QUERY_CANARY, DOC_CANARY, CALLER_TOKEN = "CANARYQ7731", "CANARYDOC5521", "tok-canary-caller-9917"
PROVIDER_TOKEN = "secret-token"   # the bearer ground_fakes.grounding writes to the provider's token file
CALL = "abcdef01abcdef01abcdef01abcdef01"


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


def ask(query="what does a SWIFT payment cost", top_k=3):
    return gr.Ask(query, "unverified", None, "shared", RetrievalSettings(top_k=top_k), "")


# ---- limits: at the limit passes, one past it is refused ----

def test_a_provider_reply_of_exactly_max_body_bytes_is_read_and_one_more_is_oversize(fake):
    doc = json.dumps(body()).encode()
    fake.reply = Reply(raw=doc + b" " * (MAX_BODY - len(doc)))   # trailing whitespace is still one JSON document
    assert run(provider(fake).search(ask(), 2.0))[0].status == "ok"
    fake.reply = Reply(raw=doc + b" " * (MAX_BODY + 1 - len(doc)))
    with pytest.raises(Unavailable, match="oversize"):
        run(provider(fake).search(ask(), 2.0))


def test_an_evidence_text_of_exactly_max_item_chars_is_kept_and_one_more_is_oversize():
    at = parse(raw(body(evidence=[ev(text="x" * mapping.MAX_ITEM_CHARS)])), LABELS, 3, False)
    assert len(at.result.passages) == 1
    with pytest.raises(Unavailable, match="oversize"):
        parse(raw(body(evidence=[ev(text="x" * (mapping.MAX_ITEM_CHARS + 1))])), LABELS, 3, False)


def test_top_k_at_its_cap_is_sent_as_max_items_and_one_more_is_refused(fake):
    run(provider(fake).search(ask(top_k=MAX_TOP_K), 2.0))
    assert fake.calls[-1][1]["max_items"] == MAX_TOP_K
    with pytest.raises(ValueError):
        RetrievalSettings(top_k=MAX_TOP_K + 1)


def test_evidence_up_to_top_k_is_all_kept_and_one_more_is_cut_to_top_k():
    items = [ev(id=f"fake:d{i}") for i in range(MAX_TOP_K + 1)]
    assert len(parse(raw(body(evidence=items[:MAX_TOP_K])), LABELS, MAX_TOP_K, False).result.passages) == MAX_TOP_K
    assert len(parse(raw(body(evidence=items)), LABELS, MAX_TOP_K, False).result.passages) == MAX_TOP_K


def test_a_search_body_of_exactly_max_body_bytes_reaches_validation_and_one_more_is_413(tmp_path, fake):
    client = TestClient(knowledge_app(tmp_path, fake, callstate=CanaryCallState()))
    headers = {"Authorization": f"Bearer {CALLER_TOKEN}", "content-type": "application/json"}
    at = b"{" + b" " * (SEARCH_MAX_BODY - 2) + b"}"
    assert len(at) == SEARCH_MAX_BODY and client.post("/search", content=at, headers=headers).status_code == 422
    assert client.post("/search", content=at + b" ", headers=headers).status_code == 413


# ---- canary: no query, document text or bearer in a log line or a span, on success and on every failure ----

class CanaryCallState:
    def get_state(self, call_id, token, caller_sid=""):
        if token != CALLER_TOKEN:
            raise PermissionError
        return {"state": "unverified", "traceparent": f"00-{'ab' * 16}-{'cd' * 8}-01"}


def _exported(exp) -> str:
    return " ".join(repr((s.name, dict(s.attributes or {}), [(e.name, dict(e.attributes or {})) for e in s.events], s.status.description))
                    for s in exp.get_finished_spans())


def _assert_clean(text: str) -> None:
    for canary in (QUERY_CANARY, DOC_CANARY, CALLER_TOKEN, PROVIDER_TOKEN):
        assert canary not in text, canary


@pytest.mark.parametrize("reply, caps, status", [
    (Reply(payload=body(evidence=[ev(text=f"A SWIFT payment costs 15 pounds. {DOC_CANARY}")])), CAPS, 200),
    (Reply(payload=body("none", reason="no_match")), CAPS, 200),
    (Reply(503, raw=f"<h1>{DOC_CANARY}</h1>".encode()), CAPS, 503),
    (Reply(raw=f"not json {DOC_CANARY}".encode()), CAPS, 503),
    (Reply(401, raw=DOC_CANARY.encode()), CAPS, 503),
    (Reply(), {**CAPS, "limits": {"max_query_chars": 10}}, 422)], ids=["found", "none", "5xx", "malformed", "refused", "query_too_long"])
def test_no_canary_reaches_the_log_or_the_spans(tmp_path, fake, mem, caplog, reply, caps, status):
    fake.reply, fake.caps = reply, Reply(payload=caps)
    client = TestClient(knowledge_app(tmp_path, fake, callstate=CanaryCallState(), tracer_provider=mem[0]))
    caplog.set_level(logging.DEBUG)
    r = client.post("/search", json={"call_id": CALL, "query": f"what does a SWIFT payment cost {QUERY_CANARY}", "tier": "unverified"},
                    headers={"Authorization": f"Bearer {CALLER_TOKEN}"})
    assert r.status_code == status
    mem[0].force_flush()
    assert mem[1].get_finished_spans()   # the search exported: a clean span list is a real check, not an empty one
    _assert_clean(caplog.text + _exported(mem[1]))


@pytest.mark.parametrize("reply", [Reply(delay=2.0), Reply(drip=0.05)], ids=["slow", "drip"])
def test_no_canary_reaches_the_log_when_the_provider_times_out(fake, caplog, reply):
    fake.reply = reply
    caplog.set_level(logging.DEBUG)
    with pytest.raises(Unavailable, match="timeout"):
        run(provider(fake).search(ask(f"what does a SWIFT payment cost {QUERY_CANARY}"), 0.3))
    _assert_clean(caplog.text)


# ---- fault: the provider drops the connection ----

def _dropping_server(reply: bytes) -> str:
    """Answers each connection with `reply` (maybe nothing) and closes it."""
    srv = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.recv(65536)
                conn.sendall(reply)
    threading.Thread(target=serve, daemon=True).start()
    return f"http://127.0.0.1:{srv.getsockname()[1]}"


@pytest.mark.parametrize("reply", [b"", b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n{"status": "fo'],
                         ids=["before_any_response", "mid_body"])
def test_a_connection_dropped_by_the_provider_is_closed(reply, caplog):
    client = GroundClient(_dropping_server(reply), PROVIDER_TOKEN)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(Unavailable) as e:
        run(client.ground(f"q {QUERY_CANARY}", "unverified", "", 1.0, top_k=3, tags=[], as_of=None, prefix="fake"))
    assert e.value.reason == "closed" and str(e.value) == "closed"
    _assert_clean(caplog.text)
