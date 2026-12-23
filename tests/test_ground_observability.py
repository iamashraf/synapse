"""What an operator can see of a provider call: three metrics, the span and log fields, the reply's provider and route_why, and the host's approved text."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import httpx
import pytest
from fastapi.testclient import TestClient
from ingest_harness import FM
from test_ground_evidence import ASK, answer, item, provider, router, search
from test_ground_service import FakeCallState
from test_otel_metrics import points
from test_otel_metrics import t as metrics_reader  # noqa: F401 (the fixture)

from synapse import otel
from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.knowledge.approved import ApprovedTexts
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.breaker import Breaker
from synapse.knowledge.ground.config import Route
from synapse.knowledge.ground.mapping import Unavailable
from synapse.redteam.ground_fakes import count_words


@pytest.fixture
def telemetry(metrics_reader):  # noqa: F811 (the imported fixture)
    return metrics_reader


REQUESTS, DURATION, SKIPS = "synapse.knowledge.provider.requests", "synapse.knowledge.provider.duration", "synapse.knowledge.provider.breaker_open"
FAIL = httpx.MockTransport(lambda req: httpx.Response(200, json={"contract": "0.1.0", "provider": {"name": "a"}, "provenance": "quotable"})
                           if req.url.path.endswith("capabilities") else httpx.Response(503))


def failing(name="a"):
    p = provider(name, answer())
    p.client._transport = FAIL
    return p


def attrs(p):
    return dict(p.attributes)


# ---- metrics ----

def test_a_found_answer_counts_one_request_and_one_duration_by_provider_route_and_outcome(telemetry):
    search(router(provider("a", answer(item("The end.")))))
    [req] = points(telemetry, REQUESTS)
    assert req.value == 1 and attrs(req) == {"synapse.knowledge.provider": "a", "synapse.knowledge.route": "r", "synapse.knowledge.outcome": "found",
                                             "synapse.knowledge.code": "ok"}
    [dur] = points(telemetry, DURATION)
    assert dur.count == 1 and attrs(dur) == {k: v for k, v in attrs(req).items() if k != "synapse.knowledge.code"}


def test_a_none_and_a_failure_are_told_apart_and_a_cache_hit_counts_nothing(telemetry):
    r = router(provider("a", answer(item("The end."))), provider("b", answer(status="none")))
    search(r)
    search(r)   # the second answer is the cache's
    r2 = router(failing(), provider("b", answer(status="none")))
    search(r2)
    seen = {(attrs(p)["synapse.knowledge.provider"], attrs(p)["synapse.knowledge.outcome"], attrs(p)["synapse.knowledge.code"]): p.value for p in points(telemetry, REQUESTS)}
    assert seen == {("a", "found", "ok"): 1, ("a", "unavailable", "http_503"): 1, ("b", "none", "ok"): 1}


def test_an_open_breaker_counts_each_skipped_call_by_provider_and_adds_no_duration(telemetry):
    p = failing()
    for _ in range(p.breaker.threshold + 2):
        search(router(p, provider("b", answer(item("The end.", n=2))), verify="off"))   # a new router each time: no cache between the calls
    [skips] = points(telemetry, SKIPS)
    assert attrs(skips) == {"synapse.knowledge.provider": "a"} and skips.value == 2
    code_of = lambda p: attrs(p)["synapse.knowledge.code"]
    assert sum(q.value for q in points(telemetry, REQUESTS) if code_of(q) == "breaker_open") == 2
    a_calls = sum(q.count for q in points(telemetry, DURATION) if attrs(q)["synapse.knowledge.provider"] == "a")
    assert a_calls == p.breaker.threshold   # only the calls that reached the provider have a time


def test_a_label_off_its_shape_becomes_other_and_the_question_is_never_a_label(telemetry):
    otel.count(__name__, REQUESTS, attrs={"synapse.knowledge.provider": "what does a wire cost?", "synapse.knowledge.outcome": "found"}, unit="{request}")
    [p] = points(telemetry, REQUESTS)
    assert attrs(p)["synapse.knowledge.provider"] == "other"


# ---- why, time and breaker on the answer ----

@pytest.mark.parametrize("route, why", [(Route(name="r", tags=["fees"], primary="a"), "tags"), (Route(name="r", scope=["cards"], primary="a"), "scope"),
                                        (Route(name="r", primary="a"), "default")])
def test_the_route_says_why_it_was_taken(route, why):
    r = gr.GroundRouter({"a": provider("a", answer(item("The end.")))}, [route], verify="off")
    served = asyncio.run(r.search(gr.Ask("q", "unverified", "fees", "cards", ASK.cfg), 3.0))
    assert served.why == why and served.provider_ms > 0 and served.breaker == "closed"


def test_a_fallback_says_which_code_sent_the_question_to_it():
    served = search(router(failing(), provider("b", answer(item("The end.", n=2)))))
    assert (served.by, served.why) == ("b", "fallback:http_503")


def test_a_cached_answer_keeps_its_why_and_has_no_provider_time():
    r = router(provider("a", answer(item("The end."))))
    search(r)
    again = search(r)
    assert (again.by, again.why, again.provider_ms) == ("cache", "default", 0.0)


def test_the_breaker_reports_closed_open_and_half_open():
    now = [0.0]
    b = Breaker(lambda: now[0], threshold=2, cooldown_s=10.0)
    assert b.state() == "closed"
    b.failure()
    b.failure()
    assert b.state() == "open"
    now[0] = 11.0
    assert b.state() == "half_open" and b.allow() and b.state() == "open"   # the probe is out
    b.success()
    assert b.state() == "closed"


# ---- the /search reply, span and log line ----

def search_app(tmp_path, monkeypatch, *providers):
    from synapse.knowledge import app as app_module
    span = MagicMock()
    monkeypatch.setattr(app_module, "trace", SimpleNamespace(get_current_span=lambda: span))
    r = router(*providers, verify="log")
    return TestClient(create_app(r, count_words, callstate=FakeCallState(), answer_log=AnswerLog(tmp_path / "answers.db"), docstore=DocStore(*[tmp_path / d for d in ("b", "d", "a", "w")]))), span


def ask(c):
    return c.post("/search", json={"call_id": "u", "query": "what does a wire cost", "tier": "verified", "tag": "fees"}, headers={"Authorization": "Bearer tok-u"})


def test_the_reply_carries_provider_route_and_why_and_the_span_the_rest(tmp_path, monkeypatch, caplog):
    c, span = search_app(tmp_path, monkeypatch, failing(), provider("b", answer(item("The end.", n=2))))
    with caplog.at_level(logging.INFO, logger="synapse.knowledge"):
        r = ask(c)
    body = r.json()
    assert (body["provider"], body["route"], body["route_why"]) == ("b", "r", "fallback:http_503")
    set_ = {c.args[0]: c.args[1] for c in span.set_attribute.call_args_list}
    assert set_["synapse.knowledge.route_why"] == "fallback:http_503" and set_["synapse.knowledge.breaker"] == "closed"
    assert set_["synapse.knowledge.verify"] == "mismatch" and set_["synapse.knowledge.provider_ms"] >= 0   # no approved store here: the item is kept, and counted
    assert "route_why=fallback:http_503 verify=mismatch" in caplog.text
    assert call("synapse.knowledge.served", "b") in span.set_attribute.call_args_list


# ---- the host's approved text ----

@pytest.fixture
def store(tmp_path):
    s = DocStore(tmp_path / "bank", tmp_path / "drafts", tmp_path / "approved", tmp_path / "withdrawn")
    for d in (s.bank, s.drafts, s.approved, s.withdrawn):
        d.mkdir()
    return s


def put(folder, name, body, extra=""):
    (folder / f"{name}.md").write_text(FM.format(aud="public", extra=extra, title="T", body=body), encoding="utf-8")


def test_the_lookup_gives_folded_text_and_tags_of_an_approved_or_bank_document_only(store):
    put(store.approved, "fees", "A  SWIFT\n" + chr(0xFB01) + "ne costs 15.", "tags: fees cards\n")
    put(store.bank, "guide", "How to open.")
    put(store.drafts, "draft", "not yet")
    put(store.withdrawn, "gone", "withdrawn text")
    look = ApprovedTexts(store)
    assert (look("fees").text, set(look("fees").tags)) == ("# T A SWIFT fine costs 15.", {"fees", "cards"})
    assert look("guide").text.endswith("How to open.") and look("guide").tags == frozenset()
    assert [look(i) for i in ("draft", "gone", "nothing", "../x", "")] == [None] * 5


def test_the_lookup_carries_the_hosts_own_audience_and_scope(store):
    (store.approved / "loans.md").write_text(FM.format(aud="verified", extra="scope: loans\n", title="T", body="Loan text."), encoding="utf-8")
    put(store.approved, "plain", "Plain text.")
    look = ApprovedTexts(store)
    assert (look("loans").audience, look("loans").scope, look("plain").audience, look("plain").scope) == ("verified", "loans", "public", "shared")


def test_a_document_is_read_again_only_when_it_changes_and_a_withdrawn_one_leaves(store):
    put(store.approved, "fees", "first text")
    look = ApprovedTexts(store)
    a = look("fees")
    assert look("fees") is a
    put(store.approved, "fees", "second text, longer")
    assert "second text" in look("fees").text
    (store.approved / "fees.md").replace(store.withdrawn / "fees.md")
    assert look("fees") is None


def test_the_cache_holds_the_most_recent_documents_only(store):
    for n in range(4):
        put(store.approved, f"d{n}", f"text {n}")
    look = ApprovedTexts(store, max_docs=2)
    for n in range(4):
        look(f"d{n}")
    assert list(look._cache) == ["d2", "d3"]


def test_an_unreadable_approved_file_is_unavailable_and_logged_by_id_only(store, caplog):
    (store.approved / "bad.md").write_bytes(b"\xff\xfe no front matter")
    with caplog.at_level(logging.ERROR):
        assert ApprovedTexts(store)("bad") is None
    assert "id=bad" in caplog.text


def test_evidence_is_verified_end_to_end_against_a_real_store(store):
    put(store.approved, "fees", "A SWIFT payment costs 15 pounds. Cards abroad cost 3 percent.", "tags: fees\n")
    r = router(provider("a", answer(item("Cards abroad cost 3 percent.", doc="fees"), item("Cards abroad cost 9 percent.", doc="fees", n=2))))
    r.approved = ApprovedTexts(store)
    assert [p.passage_id for p, _ in search(r).result.passages] == ["a:fees#1"]
    with pytest.raises(Unavailable):
        search(router(provider("a", answer(item("Cards abroad cost 3 percent.", doc="draft")))), ASK)
