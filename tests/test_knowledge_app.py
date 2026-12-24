import hmac
import logging
import time
from types import SimpleNamespace
from unittest.mock import ANY

import httpx
import pytest
from fastapi.testclient import TestClient
from knowledge_fakes import count_words

import synapse.knowledge.__main__ as main_module
from synapse.knowledge import result as gate
from synapse.knowledge.app import create_app
from synapse.knowledge.callstate_client import HttpCallState
from synapse.knowledge.gates import MAX_BODY
from synapse.knowledge.ground.router import GroundRouter
from synapse.knowledge.trim import PASSAGE_TOKEN_CAP
from synapse.providers.secrets import ConfigError
from synapse.redteam.ground_fakes import FakeProvider, Reply, body, ev, knowledge_app

SECRET_SENTENCE = "loyalty rate of 4.9 percent for existing customers"


class FakeCallState:
    def __init__(self):
        self.calls = {"v": ("tok-v", "verified"), "vv": ("tok-vv", "voice_verified"), "u": ("tok-u", "unverified"),
                      "e": ("tok-e", "ended"), "w": ("tok-w", "something_new")}

    def get_state(self, call_id: str, token: str, caller_sid="") -> dict:
        if call_id == "x":
            raise ConnectionError
        tok, state = self.calls.get(call_id, ("", ""))
        if not tok or not hmac.compare_digest(token.encode(), tok.encode()):
            raise PermissionError
        return {"state": state}


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


@pytest.fixture
def client(tmp_path, fake):
    return TestClient(knowledge_app(tmp_path, fake, callstate=FakeCallState()))


def labels(fake) -> list[str]:
    """The labels the last search asked the provider for: the tier the service settled on."""
    return fake.calls[-1][1]["labels"]


def auth(call: str) -> dict:
    return {"Authorization": f"Bearer tok-{call}"}


def post(client, call, query, tier="unverified", token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else auth(call)
    return client.post("/search", json={"call_id": call, "query": query, "tier": tier}, headers=headers)


def test_health_reports_each_providers_capabilities_state(client):
    assert client.get("/healthz").json() == {"status": "ok", "providers": {"p0": False}, "mode": "routed"}   # nothing is contacted at start
    post(client, "v", "how much is a SWIFT payment", "verified")
    assert client.get("/healthz").json() == {"status": "ok", "providers": {"p0": True}, "mode": "routed"}


def test_a_provider_that_is_down_leaves_the_service_up(tmp_path):
    c = TestClient(knowledge_app(tmp_path, callstate=FakeCallState()))   # its URL answers nothing
    assert post(c, "v", "fees", "verified").status_code == 503
    assert c.get("/healthz").json() == {"status": "ok", "providers": {"p0": False}, "mode": "routed"}


def test_search_returns_numbered_passages(client, fake):
    fake.reply = Reply(payload=body(evidence=[ev(), ev(id="fake:fees@2026-02-01", text="A SEPA payment costs 2 pounds.")]))
    r = post(client, "v", "how much is a SWIFT payment", "verified").json()
    assert r["status"] == "ok" and [p["n"] for p in r["passages"]] == [1, 2]
    assert set(r["passages"][0]) == {"n", "passage_id", "document", "doc_id", "heading_path", "audience", "effective_date", "superseded_by", "tags", "score", "text", "tokens"}
    assert r["passages"][0]["passage_id"] == "fake:fees@2026-01-01"


def test_search_returns_dates_and_trimmed_text(client):
    p = post(client, "v", "how much is a SWIFT payment", "verified").json()["passages"][0]
    assert {"effective_date", "superseded_by", "tokens"} <= set(p) and p["tokens"] <= PASSAGE_TOKEN_CAP


def test_long_passage_is_trimmed_to_the_cap(client, fake):
    filler = " ".join(f"Filler sentence number {i} about nothing." for i in range(60))
    fake.reply = Reply(payload=body(evidence=[ev(text=f"{filler} A SWIFT payment costs £20.")]))
    p = post(client, "u", "SWIFT payment", "unverified").json()["passages"][0]
    assert p["tokens"] <= PASSAGE_TOKEN_CAP and "£20" in p["text"] and "Filler sentence number 59" not in p["text"]


def test_a_none_is_not_in_context(client, fake):
    fake.reply = Reply(payload=body("none", reason="not_in_corpus"))
    assert post(client, "u", "what film is showing at the cinema tonight", "unverified").json() == {"status": "not_in_context", "gate_score": ANY, "passages": [], "low_confidence": False,
                                                                                    "settings": {}, "route": "-", "provider": "p0", "route_why": "default"}


def test_body_tier_cannot_raise_tier(client, fake):
    post(client, "u", SECRET_SENTENCE, "verified")
    assert labels(fake) == ["public"]


def test_verified_caller_asks_for_verified_passages(client, fake):
    for call in ("v", "vv"):
        post(client, call, SECRET_SENTENCE, "verified")
        assert labels(fake) == ["public", "verified"]


def test_body_tier_can_lower_tier(client, fake):
    post(client, "v", SECRET_SENTENCE, "unverified")
    assert labels(fake) == ["public"]


def test_unknown_callstate_state_is_unverified(client, fake):
    post(client, "w", SECRET_SENTENCE, "verified")
    assert labels(fake) == ["public"]


@pytest.mark.parametrize("call,token", [("v", "wrong"), ("nope", "tok-nope"), ("e", "tok-e"), ("v", "x" * 5000)])
def test_forbidden(client, call, token):
    r = post(client, call, "fees", "unverified", token=token)
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}


def test_missing_token_forbidden(client):
    assert client.post("/search", json={"call_id": "v", "query": "fees", "tier": "verified"}).status_code == 403


def test_callstate_down_refuses(client):
    r = post(client, "x", "fees", "unverified")
    assert r.status_code == 503 and r.json() == {"detail": "call state unavailable"}


@pytest.mark.parametrize("body", [{"call_id": "v", "query": ""}, {"call_id": "v", "query": "x" * 2001, "tier": "verified"},
    {"call_id": "v/../x", "query": "fees", "tier": "verified"}, {"call_id": "v", "query": "fees", "tier": "admin"},
    {"call_id": "v", "query": "fees", "tier": "verified", "k": 50}, {"call_id": "v", "query": "   ", "tier": "verified"},
    {"call_id": "", "query": "fees", "tier": "verified"}, {"call_id": "v", "query": 5, "tier": "verified"}])
def test_bad_bodies_rejected(client, body):
    assert client.post("/search", json=body, headers=auth("v")).status_code == 422


@pytest.mark.parametrize("budget", ['"5000"', "true", "false", "5000.0", "5000.5", "NaN", "0", "-5", "60001"])
def test_a_budget_that_is_not_a_whole_number_of_ms_in_range_is_a_422(client, budget):
    raw = b'{"call_id": "v", "query": "fees", "tier": "verified", "budget_ms": ' + budget.encode() + b"}"
    r = client.post("/search", content=raw, headers={**auth("v"), "content-type": "application/json"})
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"}


@pytest.mark.parametrize("body", [{"call_id": "v", "query": "SENSITIVE caller words " * 100, "tier": "verified"},
                                  {"call_id": "SENSITIVE/../x", "query": "fees", "tier": "verified"},
                                  {"call_id": "v", "query": "fees", "tier": "verified", "SENSITIVE": "x"}])
def test_validation_errors_are_fixed_text(client, body):
    r = client.post("/search", json=body, headers=auth("v"))
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"} and "SENSITIVE" not in r.text


def test_malformed_json_is_fixed_text(client):
    r = client.post("/search", content=b'{"query": "SENSITIVE', headers={**auth("v"), "content-type": "application/json"})
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "tok-v"}, {"Authorization": "Basic tok-v"}, {"Authorization": "Bearer "},
                                     {"Authorization": "Bearer " + "x" * 300}])
def test_token_shape_is_checked_before_the_body(client, headers):
    r = client.post("/search", json={"call_id": "v/../x", "query": "", "tier": "admin"}, headers=headers)
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}


def test_oversized_body_rejected(client):
    r = client.post("/search", content=b"{" + b" " * (MAX_BODY + 1000) + b"}", headers={**auth("v"), "content-type": "application/json"})
    assert r.status_code == 413


def test_oversized_body_without_length_rejected(client):
    def chunks():
        for _ in range(MAX_BODY // 1000 + 2):
            yield b" " * 1000
    r = client.post("/search", content=chunks(), headers={**auth("v"), "content-type": "application/json"})
    assert r.status_code == 413


def test_log_line_has_no_query_text(client, caplog):
    with caplog.at_level(logging.INFO, logger="synapse.knowledge"):
        post(client, "v", "how much is a SWIFT payment", "verified")
        post(client, "x", "secret question words", "verified")
    lines = [r.getMessage() for r in caplog.records if r.name == "synapse.knowledge"]
    assert len(lines) == 3 and "call_id=v" in lines[0] and "fake:fees@2026-01-01" in lines[0]
    assert lines[1] == "call_id=x call-state check failed: ConnectionError"
    assert not any("SWIFT" in line or "secret" in line or "£15" in line for line in lines)


def test_search_failure_is_503_without_detail(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("/private/path secret text")
    monkeypatch.setattr(GroundRouter, "search", boom)
    r = post(client, "v", "fees", "verified")
    assert r.status_code == 503 and r.json() == {"detail": "search unavailable"}


def _transport(fail: int, status: int = 503):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) <= fail:
            if status == 0:
                raise httpx.ConnectError("down")
            return httpx.Response(status)
        return httpx.Response(200, json={"state": "verified"})
    return httpx.MockTransport(handler), calls


def test_http_callstate_retries_once_then_refuses():
    transport, calls = _transport(fail=2, status=0)
    with pytest.raises(ConnectionError):
        HttpCallState("http://callstate", transport=transport).get_state("v", "tok")
    assert len(calls) == 2
    transport, calls = _transport(fail=1, status=503)
    assert HttpCallState("http://callstate", transport=transport).get_state("v", "tok") == {"state": "verified"}
    assert len(calls) == 2 and calls[0].headers["Authorization"] == "Bearer tok"
    assert calls[0].url.path == "/calls/v/state"


def test_http_callstate_request_meets_the_callstate_rules():
    transport, calls = _transport(fail=0)
    call_id = "0123456789abcdef0123456789abcdef"
    HttpCallState("http://callstate:8800", transport=transport).get_state(call_id, "tok")
    assert calls[0].headers["Host"] == "callstate:8800"
    assert calls[0].headers["Authorization"] == "Bearer tok"
    assert calls[0].url.path == f"/calls/{call_id}/state"


@pytest.mark.parametrize("status", [401, 403, 404])
def test_http_callstate_rejection_is_permission_error(status):
    transport, calls = _transport(fail=1, status=status)
    with pytest.raises(PermissionError):
        HttpCallState("http://callstate", transport=transport).get_state("v", "tok")
    assert len(calls) == 1


class SlowBody(httpx.SyncByteStream):
    """A call-state that answers at once but trickles its body, so no single read times out."""

    def __iter__(self):
        for _ in range(100):
            time.sleep(0.05)
            yield b" "


def test_http_callstate_has_a_total_time_cap(clock_bound):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, stream=SlowBody())
    start = time.perf_counter()
    with pytest.raises(ConnectionError):
        HttpCallState("http://callstate", transport=httpx.MockTransport(handler), total_timeout=0.5).get_state("v", "tok")
    assert len(calls) == 1
    assert not clock_bound or time.perf_counter() - start < 1.0


def test_http_callstate_default_total_cap_is_under_five_seconds():
    assert HttpCallState.TOTAL_TIMEOUT <= 4.5


def test_http_callstate_oversized_answer_is_connection_error():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=b'{"state": "' + b"v" * 20000 + b'"}'))
    with pytest.raises(ConnectionError):
        HttpCallState("http://callstate", transport=transport).get_state("v", "tok")


def test_http_callstate_bad_body_is_connection_error():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=b"not json"))
    with pytest.raises(ConnectionError):
        HttpCallState("http://callstate", transport=transport).get_state("v", "tok")


def test_unreachable_callstate_answers_503_quickly(tmp_path, clock_bound):
    c = TestClient(knowledge_app(tmp_path, callstate=HttpCallState("http://127.0.0.1:1")))
    start = time.perf_counter()
    r = c.post("/search", json={"call_id": "v", "query": "fees", "tier": "verified"}, headers=auth("v"))
    assert r.status_code == 503
    assert not clock_bound or time.perf_counter() - start < 5
    assert c.get("/healthz").json()["status"] == "ok"


def test_startup_stops_without_the_tokenizer(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_MODEL_DIR", str(tmp_path))
    monkeypatch.setattr(main_module, "from_file", lambda: "router")
    monkeypatch.setattr(main_module, "create_app", lambda *a, **kw: pytest.fail("the service started"))
    with pytest.raises(FileNotFoundError, match="fetch_models.py"):
        main_module.main()


def test_main_starts_through_the_shared_serving_config():
    from synapse import serving
    assert main_module.serve is serving.serve


def test_main_binds_loopback_by_default(monkeypatch):
    seen = {}
    monkeypatch.delenv("KNOWLEDGE_HOST", raising=False)
    monkeypatch.delenv("KNOWLEDGE_PORT", raising=False)
    monkeypatch.setattr(main_module, "from_file", lambda: "router")
    monkeypatch.setattr("synapse.memory.embed.TokenCounter", lambda d: SimpleNamespace(count_tokens=count_words))
    monkeypatch.setattr(main_module, "create_app", lambda *a, **kw: seen.update(args=a, kw=kw) or "app")
    monkeypatch.setattr(main_module, "serve", lambda app, host, port: seen.update(app=app, host=host, port=port))
    monkeypatch.setattr(main_module, "DocStore", lambda *dirs: "store")
    monkeypatch.setattr(main_module.SyncEngine, "open", lambda store, router: ("sync", store, router))
    monkeypatch.setattr(main_module.purge_clients, "build", dict)
    monkeypatch.setattr(main_module, "AnswerLog", lambda path: "answers")
    monkeypatch.setattr(main_module.PurgeEngine, "open", lambda store, sync, clients, answers: ("purge", sync, clients, answers))
    main_module.main()
    assert seen == {"app": "app", "host": "127.0.0.1", "port": 8802, "args": ("router", count_words),
                    "kw": {"docstore": "store", "sync": ("sync", "store", "router"),
                           "purge": ("purge", ("sync", "store", "router"), {}, "answers")}}
    monkeypatch.setenv("KNOWLEDGE_HOST", "0.0.0.0")
    main_module.main()
    assert seen["host"] == "0.0.0.0"


def test_main_stops_with_one_line_when_the_grounding_file_is_refused(monkeypatch):
    def refuse():
        raise ConfigError("grounding.toml: cannot read the file")
    monkeypatch.setattr(main_module, "from_file", refuse)
    monkeypatch.setattr(main_module, "create_app", lambda *a, **kw: pytest.fail("the service started"))
    with pytest.raises(SystemExit) as e:
        main_module.main()
    assert e.value.code == "knowledge: grounding.toml: cannot read the file"


@pytest.mark.parametrize("status,score,low", [("ok", gate.GATE_THRESHOLD + 0.01, True), ("ok", gate.GATE_THRESHOLD + gate.LOW_CONFIDENCE_MARGIN + 0.01, False),
                                              ("not_in_context", gate.GATE_THRESHOLD - 0.1, False)])
def test_low_confidence_is_a_thin_pass_only(status, score, low):
    from synapse.knowledge.app import response_body
    assert gate.LOW_CONFIDENCE_MARGIN == 0.05
    assert response_body(gate.SearchResult(status, score, []), "q", count_words)["low_confidence"] is low


def _http_app(tmp_path, transport):
    return TestClient(knowledge_app(tmp_path, callstate=HttpCallState("http://callstate", transport=transport)))


def test_the_workers_sid_header_is_forwarded_unchanged_to_call_state(tmp_path):
    transport, calls = _transport(fail=0)
    c = _http_app(tmp_path, transport)
    body = {"call_id": "v", "query": "fees", "tier": "unverified"}
    c.post("/search", json=body, headers={"Authorization": "Bearer tok", "X-Caller-Sid": "PA_first"})
    c.post("/search", json=body, headers={"Authorization": "Bearer tok"})
    assert [r.headers.get("x-caller-sid") for r in calls] == ["PA_first", None]


@pytest.mark.parametrize("status,answer", [(403, 403), (409, 503)])
def test_call_state_refusing_the_sid_means_no_search(tmp_path, status, answer):
    transport, _ = _transport(fail=9, status=status)
    c = _http_app(tmp_path, transport)
    r = c.post("/search", json={"call_id": "v", "query": "fees", "tier": "verified"}, headers={"Authorization": "Bearer tok", "X-Caller-Sid": "PA_x"})
    assert r.status_code == answer


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_call_state_refusal_is_one_bare_forbidden_never_bad_token(tmp_path, status):
    t = httpx.MockTransport(lambda r: httpx.Response(status, json={"detail": "bad token", "why": "secret detail"}))
    c = TestClient(knowledge_app(tmp_path, callstate=HttpCallState("http://callstate", transport=t)))
    body = {"call_id": "v", "query": "fees", "tier": "verified"}
    r = c.post("/search", json=body, headers=auth("v"))
    assert (r.status_code, r.json()) == (403, {"detail": "forbidden"})
    from test_answerlog import rec
    r = c.post("/answers", json=rec(call_id="v").model_dump(mode="json"), headers=auth("v"))
    assert (r.status_code, r.json()) == (403, {"detail": "forbidden"})


def test_the_providers_budget_is_the_search_budget_less_the_call_state_time(tmp_path):
    """The call-state check shares KNOWLEDGE_TIMEOUT_S with the provider: what it used is subtracted, not added on top."""
    from synapse.knowledge.ground.router import SEARCH_BUDGET_S, Served

    class SlowState(FakeCallState):
        def get_state(self, *a, **kw):
            time.sleep(0.3)
            return super().get_state(*a, **kw)

    seen = []

    class Router:
        async def search(self, ask, remaining_s):
            seen.append(remaining_s)
            return Served(gate.SearchResult("not_in_context", 0.0, []), "stub")

        mode = "routed"

        def route_name(self, ask):
            return "-"

        def caps_loaded(self):
            return {}

        async def aclose(self):
            pass

    c = TestClient(create_app(Router(), count_words, callstate=SlowState(), settings={}))
    assert post(c, "u", "fees").status_code == 200
    assert SEARCH_BUDGET_S - 0.6 < seen[0] <= SEARCH_BUDGET_S - 0.3


def test_a_question_at_the_ceiling_in_wide_characters_passes_the_body_cap_and_a_long_one_is_a_422_not_an_outage(tmp_path, caplog):
    """OUTER_QUERY_CHARS is the one ceiling: 2000 three-byte characters are over 4 KB and still reach the validator."""
    from synapse.knowledge.ground.config import OUTER_QUERY_CHARS
    wide = chr(0x20AC)
    f = FakeProvider()
    try:
        c = TestClient(knowledge_app(tmp_path, f, callstate=FakeCallState()))

        def post_q(q):
            return c.post("/search", json={"call_id": "u", "query": q, "tier": "unverified"}, headers=auth("u"))
        with caplog.at_level(logging.INFO, logger="synapse.knowledge"):
            long = post_q(wide * OUTER_QUERY_CHARS)   # the provider's own limit (300) is smaller: refused, not truncated
            assert (long.status_code, long.json()) == (422, {"detail": "query too long"}) and f.calls == []
        assert "status=query_too_long" in caplog.text and "ground_unavailable" not in caplog.text
        assert post_q(wide * (OUTER_QUERY_CHARS + 1)).status_code == 422   # over the ceiling: the generic refusal
    finally:
        f.close()


def test_a_worker_budget_below_the_service_budget_is_what_the_provider_is_given_less_the_reply_hop(tmp_path):
    from synapse.knowledge.ground.router import REPLY_S, SEARCH_BUDGET_S, Served

    seen = []

    class Router:
        async def search(self, ask, remaining_s):
            seen.append(remaining_s)
            return Served(gate.SearchResult("not_in_context", 0.0, []), "stub")

        mode = "routed"

        def route_name(self, ask):
            return "-"

        def caps_loaded(self):
            return {}

        async def aclose(self):
            pass

    c = TestClient(create_app(Router(), count_words, callstate=FakeCallState(), settings={}))
    for ms in (2000, 60_000):
        r = c.post("/search", json={"call_id": "u", "query": "fees", "tier": "unverified", "budget_ms": ms}, headers=auth("u"))
        assert r.status_code == 200
    assert 1.8 - 0.1 < seen[0] <= 2.0 - REPLY_S and SEARCH_BUDGET_S - 0.1 < seen[1] <= SEARCH_BUDGET_S   # never above the service's own budget
