"""The knowledge service with the provider layer on: /search through a fake provider, the worker's own client reading the answer,
the answer record taking a provider's passage id, and the flag off leaving the built-in path alone."""
import asyncio
import hmac
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from ground_fakes import FakeProvider, Reply, body, ev
from knowledge_fakes import FakeEmbedder, count_words, drop_floor_for_fake_scores, write

from synapse.knowledge import result as gate
from synapse.knowledge import search
from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from synapse.workers.knowledge import KnowledgeClient, KnowledgeUnavailable


class FakeCallState:
    def __init__(self):
        self.calls = {"v": ("tok-v", "verified"), "u": ("tok-u", "unverified"), "a": ("tok-a", "unverified")}
        self.slow = 0.0

    def get_state(self, call_id: str, token: str, caller_sid="") -> dict:
        time.sleep(self.slow)
        tok, state = self.calls.get(call_id, ("", ""))
        if not tok or not hmac.compare_digest(token.encode(), tok.encode()):
            raise PermissionError
        return {"state": state, **({"agent": "cards_help"} if call_id == "a" else {})}


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


@pytest.fixture
def env(tmp_path, monkeypatch, fake):
    token = tmp_path / "ground-token"
    token.write_text("secret-token")
    token.chmod(0o600)
    monkeypatch.setenv("KNOWLEDGE_GROUND_URL", fake.url)
    monkeypatch.setenv("KNOWLEDGE_GROUND_TOKEN_FILE", str(token))
    docs = tmp_path / "docs"
    docs.mkdir()
    write(docs, "savings-x", "public", "# Savings\n## Rates\nOur savings rate for new customers is 3 percent.")
    monkeypatch.setattr(search, "METHOD", "fused")
    monkeypatch.setattr(search, "GATE_SIGNAL", "cosine_top")
    drop_floor_for_fake_scores(monkeypatch)
    monkeypatch.setattr(gate, "GATE_THRESHOLD", 0.3)
    return Index.build(load_corpus(docs, count_words), FakeEmbedder())


def make(env, tmp_path, **kw):
    return create_app(index=env, callstate=FakeCallState(), answer_log=AnswerLog(tmp_path / "answers.db"), **kw)


def post(client, call="u", query="what does a SWIFT payment cost", tier="verified", **extra):
    return client.post("/search", json={"call_id": call, "query": query, "tier": tier, **extra}, headers={"Authorization": f"Bearer tok-{call}"})


def test_found_is_a_normal_answer_with_the_providers_passage(env, tmp_path, fake):
    r = post(TestClient(make(env, tmp_path)))
    assert r.status_code == 200
    out = r.json()
    assert out["status"] == "ok" and out["low_confidence"] is False and "cached" not in out
    (p,) = out["passages"]
    assert (p["n"], p["passage_id"], p["audience"], p["effective_date"], p["text"]) == (1, "fake:fees@2026-01-01", "public", "2026-01-01", "A SWIFT payment costs 15 pounds.")
    assert fake.calls[0][1]["labels"] == ["public"]   # the caller is unverified, whatever the worker asked for


def test_a_verified_caller_asks_for_both_labels(env, tmp_path, fake):
    fake.reply = Reply(payload=body(evidence=[ev(labels=("public", "verified"))]))
    out = post(TestClient(make(env, tmp_path)), call="v").json()
    assert fake.calls[0][1]["labels"] == ["public", "verified"] and out["passages"][0]["audience"] == "verified"


def test_a_leak_of_a_verified_document_to_an_unverified_caller_is_unavailable_and_falls_back(env, tmp_path, fake):
    fake.reply = Reply(payload=body(evidence=[ev(labels=("verified",))]))
    out = post(TestClient(make(env, tmp_path)), query="savings rate for new customers").json()
    assert [p["passage_id"] for p in out["passages"]] == ["savings-x#0"]   # the built-in answered, the leak never left the service


def test_none_is_not_in_context_and_the_built_in_is_not_asked(env, tmp_path, fake):
    fake.reply = Reply(payload=body("none", reason="not_in_corpus"))
    out = post(TestClient(make(env, tmp_path)), query="savings rate for new customers").json()   # the built-in could answer this
    assert out["status"] == "not_in_context" and out["passages"] == []


@pytest.mark.parametrize("reply", [Reply(500), Reply(raw=b"nope"), Reply(payload=body("none", reason="deadline")), Reply(429, headers={"Retry-After": "5"})])
def test_unavailable_with_no_fallback_is_a_503_not_a_refusal(env, tmp_path, monkeypatch, fake, reply):
    monkeypatch.setenv("KNOWLEDGE_GROUND_FALLBACK", "none")
    fake.reply = reply
    r = post(TestClient(make(env, tmp_path)))
    assert (r.status_code, r.json()) == (503, {"detail": "search unavailable"})


def test_unavailable_with_the_built_in_fallback_answers_from_it_and_the_outage_is_logged(env, tmp_path, fake, caplog):
    fake.reply = Reply(503)
    caplog.set_level("INFO", logger="synapse.knowledge")
    out = post(TestClient(make(env, tmp_path)), query="savings rate for new customers").json()
    assert out["status"] == "ok" and out["passages"][0]["passage_id"] == "savings-x#0"
    assert "served=builtin provider_error=http_503" in caplog.text   # an outage the fallback hid must still show


def test_the_workers_own_client_reads_each_outcome(env, tmp_path, fake, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_GROUND_FALLBACK", "none")
    app = make(env, tmp_path)

    async def ask(question):
        client = KnowledgeClient("u", "tok-u", agent="a", base_url="http://k", transport=httpx.ASGITransport(app=app))
        try:
            return await client.search(question)
        finally:
            await client.aclose()
    assert asyncio.run(ask("swift fee"))["passages"][0]["passage_id"] == "fake:fees@2026-01-01"
    fake.reply = Reply(payload=body("none", reason="below_gate"))
    assert asyncio.run(ask("mortgage rate"))["status"] == "not_in_context"
    fake.reply = Reply(500)
    with pytest.raises(KnowledgeUnavailable):
        asyncio.run(ask("card limit"))


def test_the_answer_record_takes_a_providers_passage_id(env, tmp_path):
    client = TestClient(make(env, tmp_path))
    p = post(client).json()["passages"][0]
    record = {"answer_id": "a" * 32, "call_id": "u", "agent": "general_help", "question": "what does a SWIFT payment cost",
              "passages": [{k: p[k] for k in ("passage_id", "n", "document", "effective_date", "superseded_by", "tags")}],
              "cited": [p["passage_id"]], "spoken": "A SWIFT payment costs 15 pounds.", "status": "cited", "failures": [],
              "checks": {"citation": "pass", "figures": "pass", "advice": "pass", "currency": "pass"}, "model_calls": 1,
              "tokens": {"input": 1, "cache_read": 0, "cache_creation": 0, "output": 1}, "total_ms": 5, "cache": "miss", "cache_key": "b" * 32,
              "created_at": "2026-12-22T00:00:00+00:00"}
    r = client.post("/answers", json=record, headers={"Authorization": "Bearer tok-u"})
    assert (r.status_code, r.json()) == (200, {"stored": True})


def test_a_slow_call_state_leaves_the_provider_less_time(env, tmp_path, fake):
    callstate = FakeCallState()
    callstate.slow = 1.0
    post(TestClient(create_app(index=env, callstate=callstate, answer_log=AnswerLog(tmp_path / "answers.db"))))
    assert 700 < fake.calls[0][1]["deadline_ms"] < 900   # 2.3 s budget, 1.0 s spent, less the 0.4 s fallback reserve


def test_flag_off_the_service_never_builds_the_layer(env, tmp_path, monkeypatch, fake):
    monkeypatch.delenv("KNOWLEDGE_GROUND_URL")
    out = post(TestClient(make(env, tmp_path)), query="savings rate for new customers").json()
    assert out["passages"][0]["passage_id"] == "savings-x#0" and fake.calls == []


def logged(caplog) -> str:
    return "\n".join(r.getMessage() for r in caplog.records if r.name == "synapse.knowledge" and "call_id=" in r.getMessage())


def test_the_agent_label_comes_from_call_state(env, tmp_path, fake):
    post(TestClient(make(env, tmp_path)), call="a")
    assert fake.calls[0][1]["labels"] == ["public", "agent:cards_help"]


def test_a_header_cannot_name_an_agent(env, tmp_path, fake):
    """The agent is a label, so it is access: only call state may name it. A header names the built-in scope as before, never a provider label."""
    for call, header in (("u", "loans_help"), ("a", "loans_help")):
        TestClient(make(env, tmp_path)).post("/search", json={"call_id": call, "query": f"question {call}", "tier": "verified"},
                                             headers={"Authorization": f"Bearer tok-{call}", "X-Synapse-Agent": header})
    assert fake.calls[0][1]["labels"] == ["public"]   # no agent in call state: no agent label, whatever the header says
    assert fake.calls[1][1]["labels"] == ["public", "agent:cards_help"]   # call state wins over the header


def test_the_app_starts_and_stops_with_the_flag_on(env, tmp_path, fake):
    with TestClient(make(env, tmp_path)) as client:
        assert client.get("/healthz").status_code == 200


def test_a_verified_call_that_asks_for_the_unverified_tier_gets_the_unverified_labels(env, tmp_path, fake):
    post(TestClient(make(env, tmp_path)), call="v", tier="unverified")
    assert fake.calls[0][1]["labels"] == ["public"]


def test_flag_off_the_search_log_line_is_the_one_it_always_was(env, tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("KNOWLEDGE_GROUND_URL")
    caplog.set_level("INFO", logger="synapse.knowledge")
    post(TestClient(make(env, tmp_path)), query="savings rate for new customers")
    line = logged(caplog)
    assert "served=" not in line and "provider_error=" not in line and " top_k=3 ms=" in line


def test_the_no_fallback_outage_carries_its_code_in_the_log(env, tmp_path, monkeypatch, fake, caplog):
    monkeypatch.setenv("KNOWLEDGE_GROUND_FALLBACK", "none")
    fake.reply = Reply(500)
    caplog.set_level("INFO", logger="synapse.knowledge")
    assert post(TestClient(make(env, tmp_path))).status_code == 503
    assert "status=ground_unavailable" in logged(caplog) and "served=none provider_error=http_500" in logged(caplog)


@pytest.mark.parametrize("status", [401, 404, 422])
def test_a_config_error_with_no_fallback_is_a_503_search_unavailable_with_its_own_code(env, tmp_path, monkeypatch, fake, caplog, status):
    monkeypatch.setenv("KNOWLEDGE_GROUND_FALLBACK", "none")
    fake.reply = Reply(status)
    caplog.set_level("INFO", logger="synapse.knowledge")
    r = post(TestClient(make(env, tmp_path)))
    assert (r.status_code, r.json()) == (503, {"detail": "search unavailable"})
    assert f"provider_error=config_http_{status}" in logged(caplog)


def test_a_body_that_breaks_the_contract_in_an_odd_way_still_falls_back(env, tmp_path, fake):
    fake.reply = Reply(payload=body("none", reason=["x"]) | {"evidence": [{"labels": [[1]]}]})
    out = post(TestClient(make(env, tmp_path)), query="savings rate for new customers").json()
    assert out["passages"][0]["passage_id"] == "savings-x#0"


def test_a_built_in_search_that_raises_is_a_503(env, tmp_path, fake, monkeypatch):
    fake.reply = Reply(503)
    monkeypatch.setattr(Index, "search", lambda *a, **k: 1 / 0)
    r = post(TestClient(make(env, tmp_path)))
    assert (r.status_code, r.json()) == (503, {"detail": "search unavailable"})


def test_the_shutdown_closes_the_providers_clients(env, tmp_path, fake):
    with TestClient(make(env, tmp_path)) as client:
        assert post(client).status_code == 200
