"""The provider layer: client and router against a fake provider server, every outcome and fault, with the real Synapse types."""
import asyncio
import hashlib
import json
import logging
import socket
import time

import httpx
import pytest
from ground_fakes import CAPS, FakeProvider, Reply, body, ev

from synapse.knowledge import search
from synapse.knowledge.ground import mapping
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import MAX_BODY, GroundClient
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.passages import Passage
from synapse.knowledge.search import SearchResult
from synapse.knowledge.settings import RetrievalSettings

LABELS = frozenset({"public"})
ASK = gr.Ask("what does a SWIFT payment cost", "unverified", None, "shared", RetrievalSettings())


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


def provider(fake, clock=time.monotonic) -> gr.RemoteProvider:
    return gr.RemoteProvider("ground", GroundClient(fake.url, "secret-token"), clock)


def run(coro):
    return asyncio.run(coro)


def raw(payload) -> bytes:
    return json.dumps(payload).encode()


def parse(raw, labels, top_k, allow_old, prefix="fake"):
    return mapping.parse(raw, labels, top_k, allow_old, prefix)


def reason_of(payload, labels=LABELS, top_k=3, allow_old=False, as_raw=None) -> str:
    with pytest.raises(Unavailable) as e:
        parse(as_raw if as_raw is not None else raw(payload), labels, top_k, allow_old)
    return e.value.reason


# ---- mapping: unit ----

def test_found_maps_evidence_to_a_real_passage():
    g = parse(raw(body(evidence=[ev(tags=["fees", "not-a-domain-tag"], title="")])), LABELS, 3, False)
    (p, s), = g.result.passages
    assert isinstance(p, Passage) and isinstance(g.result, SearchResult)
    assert (p.passage_id, p.doc_id, p.document, p.audience, p.effective_date, p.superseded_by, p.tags) == \
        ("fake:fees@2026-01-01", "fees", "fees", "public", "2026-01-01", None, ("fees",))
    assert p.heading_path == "Fees > Abroad" and g.result.status == "ok" and s == g.result.gate_score == 1.0
    assert g.index_version == "v1" and g.cacheable


def test_verified_label_makes_a_verified_passage():
    g = parse(raw(body(evidence=[ev(labels=("public", "verified"))])), frozenset({"public", "verified"}), 3, False)
    assert g.result.passages[0][0].audience == "verified"


def test_low_confidence_and_degraded_sit_at_the_gate():
    for flag in ("low_confidence", "degraded"):
        g = parse(raw(body(**{flag: True})), LABELS, 3, False)
        assert g.result.gate_score == search.effective_threshold()
    assert not parse(raw(body(degraded=True)), LABELS, 3, False).cacheable


def test_more_evidence_than_top_k_is_cut_not_refused():
    many = [ev(id=f"fake:d{i}") for i in range(5)]
    assert len(parse(raw(body(evidence=many)), LABELS, 2, False).result.passages) == 2


def test_unknown_fields_are_ignored_and_unknown_reasons_are_none():
    g = parse(raw(body("none", reason="brand_new_reason", future={"x": 1})), LABELS, 3, False)
    assert g.result.status == "not_in_context" and g.result.passages == [] and g.cacheable
    assert parse(raw(body(evidence=[ev(future=1)], future=2)), LABELS, 3, False).result.status == "ok"


@pytest.mark.parametrize("reason", ["deadline", "step_limit"])
def test_none_for_deadline_or_step_limit_is_unavailable(reason):
    assert reason_of(body("none", reason=reason)) == reason


@pytest.mark.parametrize("name,payload,why", [
    ("wrong label", body(evidence=[ev(labels=("staff",))]), "labels"),
    ("one wrong of two", body(evidence=[ev(), ev(id="x", labels=("public", "verified"))]), "labels"),
    ("no labels", body(evidence=[ev(labels=())]), "labels"),
    ("sha mismatch", body(evidence=[ev(sha256="0" * 64)]), "sha256"),
    ("empty found", body("found", evidence=[]), "empty"),
    ("none with evidence", body("none", evidence=[ev()], reason="not_in_corpus"), "schema"),
    ("unknown status", body("clarify"), "schema"),
    ("no index_version", {k: v for k, v in body().items() if k != "index_version"}, "schema"),
    ("evidence not a list", body(evidence="x"), "schema"),
    ("no date", body(evidence=[ev(effective_date=None)]), "date"),
    ("bad date", body(evidence=[ev(effective_date="soon")]), "date"),
    ("superseded", body(evidence=[ev(superseded_by="fees-2")]), "currency"),
    ("missing text", body(evidence=[{k: v for k, v in ev().items() if k != "text"}]), "schema"),
    ("degraded not bool", body(degraded="yes"), "schema"),
    ("tags not a list", body(evidence=[ev(tags="fees")]), "schema")])
def test_a_body_that_breaks_the_contract_is_unavailable(name, payload, why):
    assert reason_of(payload) == why


def test_not_json_and_not_an_object_are_unavailable():
    assert reason_of(None, as_raw=b"{nope") == "json"
    assert reason_of(None, as_raw=b"[]") == "schema"
    assert reason_of(None, as_raw=b"[" * 100000) == "json"


def test_superseded_evidence_is_allowed_when_an_edition_was_asked_for():
    assert parse(raw(body(evidence=[ev(superseded_by="fees-2")])), LABELS, 3, True).result.status == "ok"


def test_the_sha_is_over_the_normalised_text_and_the_normalised_text_is_what_is_kept():
    loose = "a  b\xa0c\n d"   # NFKC turns the no-break space into a space; whitespace collapses
    tight = "a b c d"
    item = ev(text=loose, sha256=hashlib.sha256(tight.encode()).hexdigest())
    assert parse(raw(body(evidence=[item])), LABELS, 3, False).result.passages[0][0].text == tight
    assert reason_of(body(evidence=[ev(text=loose, sha256=hashlib.sha256(loose.encode()).hexdigest())])) == "sha256"


# ---- client: real HTTP ----

def test_request_carries_labels_by_tier_deadline_max_items_and_the_bearer(fake):
    p = provider(fake)
    run(p.search(ASK, 1.5))
    run(p.search(gr.Ask("another question", "verified", None, "shared", RetrievalSettings(top_k=5)), 1.5))
    (h1, b1), (h2, b2) = fake.calls
    assert b1["query"] == ASK.query and b1["labels"] == ["public"] and 1300 < b1["deadline_ms"] <= 1500 and b1["max_items"] == 3
    assert h1["Accept-Encoding"] == "identity"
    assert b2["labels"] == ["public", "verified"] and b2["max_items"] == 5
    assert h1["Authorization"] == "Bearer secret-token"


def test_tags_are_sent_only_when_the_provider_declares_them(fake):
    p = provider(fake)

    async def go():
        await p.search(gr.Ask("q two", "unverified", ("fees", "cards"), "shared", RetrievalSettings()), 1.5)
        await p.search(gr.Ask("q three", "unverified", "cards", "shared", RetrievalSettings()), 1.5)
    run(go())
    assert ["tags" in b for _, b in fake.calls] == [True, False] and fake.calls[0][1]["tags"] == ["fees"]


@pytest.mark.parametrize("caps", [{**CAPS, "provenance": "ungrounded"}, {**CAPS, "contract": "1.0"}])
def test_an_ungrounded_provider_or_another_contract_major_is_not_used(fake, caps):
    fake.caps = Reply(payload=caps)
    p = provider(fake)

    async def go():
        await p.refresh_caps()
        await p.search(ASK, 1.5)
    with pytest.raises(Unavailable, match="unsupported"):
        run(go())
    assert fake.calls == []


@pytest.mark.parametrize("reply,reason", [
    (Reply(500), "http_500"), (Reply(503), "http_503"), (Reply(429), "http_429"), (Reply(401), "config_http_401"),
    (Reply(422), "config_http_422"), (Reply(404), "config_http_404"), (Reply(408), "http_408"), (Reply(raw=b"nope"), "json"), (Reply(raw=b""), "json"),
    (Reply(payload=body(evidence=[ev(labels=("staff",))])), "labels"), (Reply(payload=body(evidence=[ev(sha256="0" * 64)])), "sha256"),
    (Reply(payload=body("found", evidence=[])), "empty"), (Reply(payload=body("none", reason="deadline")), "deadline"),
    (Reply(raw=b"x" * (MAX_BODY + 1)), "oversize")])
def test_each_fault_is_unavailable_with_its_code(fake, reply, reason):
    fake.reply = reply
    with pytest.raises(Unavailable) as e:
        run(provider(fake).search(ASK, 1.5))
    assert e.value.reason == reason


def test_a_slow_answer_ends_at_the_deadline(fake):
    fake.reply = Reply(delay=4.0)
    with pytest.raises(Unavailable, match="timeout"):   # the reply would have come at 4 s
        run(provider(fake).search(ASK, 0.2))


@pytest.mark.timing
def test_a_slow_answer_does_not_hold_the_caller_past_its_deadline(fake):
    fake.reply = Reply(delay=4.0)
    t = time.monotonic()
    with pytest.raises(Unavailable):
        run(provider(fake).search(ASK, 0.2))
    assert time.monotonic() - t < 1.0


def test_a_slow_drip_body_cannot_outlast_the_deadline(fake):
    fake.reply = Reply(drip=0.05)   # the body is a few hundred bytes: many seconds at one byte per 50 ms
    with pytest.raises(Unavailable, match="timeout"):
        run(provider(fake).search(ASK, 0.3))


@pytest.mark.timing
def test_a_slow_drip_body_does_not_hold_the_caller_past_its_deadline(fake):
    fake.reply = Reply(drip=0.05)
    t = time.monotonic()
    with pytest.raises(Unavailable):
        run(provider(fake).search(ASK, 0.3))
    assert time.monotonic() - t < 1.0


def dead_url() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


def test_a_provider_that_is_down_is_unavailable_not_an_error():
    p = gr.RemoteProvider("ground", GroundClient(dead_url(), "t"))   # construction touches nothing
    with pytest.raises(Unavailable, match="caps_unknown"):
        run(p.search(ASK, 1.0))


def test_429_with_retry_after_keeps_the_primary_skipped_until_it_passes(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0])
    fake.reply = Reply(429, headers={"Retry-After": "7"})
    with pytest.raises(Unavailable, match="http_429"):
        run(p.search(ASK, 1.0))
    with pytest.raises(Unavailable, match="breaker_open"):
        run(p.search(ASK, 1.0))
    assert len(fake.calls) == 1
    now[0] += 7.5
    fake.reply = Reply()
    assert run(p.search(ASK, 1.0))[0].status == "ok" and len(fake.calls) == 2


def test_429_without_retry_after_falls_through_but_does_not_trip_alone(fake):
    p = provider(fake)
    fake.reply = Reply(429)
    for _ in range(2):
        with pytest.raises(Unavailable, match="http_429"):
            run(p.search(ASK, 1.0))
    assert len(fake.calls) == 2
    with pytest.raises(Unavailable, match="http_429"):
        run(p.search(ASK, 1.0))
    with pytest.raises(Unavailable, match="breaker_open"):   # the third in a row opened it
        run(p.search(ASK, 1.0))


def test_retry_after_is_capped_and_a_date_is_no_hint(fake):
    p = provider(fake)
    fake.reply = Reply(429, headers={"Retry-After": "99999"})
    with pytest.raises(Unavailable) as e:
        run(p.search(ASK, 1.0))
    assert e.value.retry_after_s == 30.0
    p2 = provider(fake)
    fake.reply = Reply(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})
    with pytest.raises(Unavailable) as e:
        run(p2.search(ASK, 1.0))
    assert e.value.retry_after_s == 0.0


def test_breaker_opens_after_three_failures_and_lets_one_probe_through(fake):
    now = [0.0]
    p = provider(fake, lambda: now[0])
    fake.reply = Reply(503)
    for _ in range(3):
        with pytest.raises(Unavailable, match="http_503"):
            run(p.search(ASK, 1.0))
    with pytest.raises(Unavailable, match="breaker_open"):
        run(p.search(ASK, 1.0))
    now[0] += gr.BREAKER_COOLDOWN_S
    with pytest.raises(Unavailable, match="http_503"):   # the probe fails: open again, for a full cooldown
        run(p.search(ASK, 1.0))
    with pytest.raises(Unavailable, match="breaker_open"):
        run(p.search(ASK, 1.0))
    assert len(fake.calls) == 4
    now[0] += gr.BREAKER_COOLDOWN_S
    fake.reply = Reply()
    assert run(p.search(ASK, 1.0))[0].status == "ok"
    assert run(p.search(ASK, 1.0))[0].status == "ok"   # closed again


def test_a_probe_the_worker_cancelled_does_not_wedge_the_breaker(fake):
    now = [0.0]
    p = provider(fake, lambda: now[0])
    fake.reply = Reply(503)
    for _ in range(3):
        with pytest.raises(Unavailable):
            run(p.search(ASK, 1.0))
    now[0] += gr.BREAKER_COOLDOWN_S
    fake.reply = Reply(delay=3.0)

    async def go():
        probe = asyncio.create_task(p.search(ASK, 2.0))
        await asyncio.sleep(0.3)
        probe.cancel()   # the worker's timeout: nothing reports back
        with pytest.raises(asyncio.CancelledError):
            await probe
    run(go())
    assert p.breaker.blocked()   # one probe at a time
    now[0] += gr.BREAKER_COOLDOWN_S
    assert not p.breaker.blocked()


def test_too_little_time_left_is_unavailable_without_a_call(fake):
    with pytest.raises(Unavailable, match="no_time"):
        run(provider(fake).search(ASK, 0.01))
    assert fake.calls == []


def test_the_token_and_the_query_never_reach_the_logs(fake, caplog):
    fake.reply = Reply(500)
    caplog.set_level(logging.DEBUG)
    r = gr.GroundRouter(provider(fake), None)
    with pytest.raises(Unavailable):
        run(r.search(ASK, 1.0))
    assert "ground provider=ground unavailable" in caplog.text
    assert "secret-token" not in caplog.text and ASK.query not in caplog.text


# ---- router ----

class Builtin:
    def __init__(self):
        self.asks = []

    def __call__(self, ask):
        self.asks.append(ask)
        return SearchResult("ok", 0.9, [(Passage("bank#0", "bank", "Bank", "Bank", "public", "built in"), 0.9)])


def router(fake, builtin=None, clock=time.monotonic) -> gr.GroundRouter:
    return gr.GroundRouter(provider(fake, clock), gr.BuiltinProvider(builtin) if builtin else None, clock)


def test_found_is_cached_under_provider_index_version_labels_and_query(fake):
    r = router(fake)

    async def go():
        a = await r.search(ASK, 2.0)
        b = await r.search(gr.Ask("  WHAT does a swift payment COST ", "unverified", None, "shared", RetrievalSettings()), 2.0)   # same question, normalised
        assert a.result is b.result and b.by == "cache" and len(fake.calls) == 1
        await r.search(gr.Ask(ASK.query, "verified", None, "shared", RetrievalSettings()), 2.0)   # other labels: another key
        await r.search(gr.Ask(ASK.query, "unverified", "fees", "shared", RetrievalSettings()), 2.0)   # other tags: another key
        assert len(fake.calls) == 3
        fake.reply = Reply(payload=body(index_version="v2"))
        await r.search(gr.Ask("a different question", "unverified", None, "shared", RetrievalSettings()), 2.0)   # the index moved on
        await r.search(ASK, 2.0)
        assert len(fake.calls) == 5
    run(go())


def test_none_is_cached_and_final(fake):
    fake.reply = Reply(payload=body("none", reason="not_in_corpus"))
    fallback = Builtin()
    r = router(fake, fallback)
    out = run(r.search(ASK, 2.0))
    assert out.result.status == "not_in_context" and out.by == "provider" and fallback.asks == []   # no fallthrough, no retry
    run(r.search(ASK, 2.0))
    assert len(fake.calls) == 1


def test_a_cache_entry_expires(fake):
    now = [0.0]
    r = router(fake, clock=lambda: now[0])
    run(r.search(ASK, 2.0))
    now[0] += gr.CACHE_TTL_S + 1
    run(r.search(ASK, 2.0))
    assert len(fake.calls) == 2


def test_the_cache_is_bounded(fake, monkeypatch):
    monkeypatch.setattr(gr, "CACHE_MAX", 2)
    r = router(fake)

    async def go():
        for q in ("one one", "two two", "three three"):
            await r.search(gr.Ask(q, "unverified", None, "shared", RetrievalSettings()), 2.0)
    run(go())
    assert len(r._cache) == 2


def test_unavailable_is_never_cached_and_degraded_is_not(fake):
    r = router(fake)
    fake.reply = Reply(500)
    for _ in range(2):
        with pytest.raises(Unavailable):
            run(r.search(ASK, 2.0))
    fake.reply = Reply(payload=body(degraded=True))
    run(r.search(ASK, 2.0))
    run(r.search(ASK, 2.0))
    assert len(fake.calls) == 4


def test_unavailable_falls_through_to_the_built_in_search_and_that_answer_is_not_cached(fake):
    fake.reply = Reply(503)
    fallback = Builtin()
    r = router(fake, fallback)
    out = run(r.search(ASK, 2.0))
    assert (out.by, out.primary_error) == ("builtin", "http_503") and out.result.passages[0][0].passage_id == "bank#0" and len(fallback.asks) == 1 and fallback.asks[0].query == ASK.query
    assert len(r._cache) == 0


def test_without_a_fallback_unavailable_reaches_the_caller(fake):
    fake.reply = Reply(500)
    with pytest.raises(Unavailable):
        run(router(fake).search(ASK, 2.0))


def test_the_primary_leaves_time_for_the_fallback(fake):
    fake.reply = Reply(delay=5.0)
    out = run(router(fake, Builtin()).search(ASK, 1.0))
    assert out.result.status == "ok" and out.primary_error == "timeout"
    assert 300 < fake.calls[0][1]["deadline_ms"] <= 500   # 1.0 s left, less the 0.4 s reserve and the 0.1 s grace the client adds


def test_no_time_left_goes_straight_to_the_fallback(fake):
    out = run(router(fake, Builtin()).search(ASK, 0.3))
    assert (out.by, out.primary_error) == ("builtin", "no_time") and fake.calls == []


def test_a_provider_down_at_start_leaves_the_service_degraded_not_stopped():
    r = gr.GroundRouter(gr.RemoteProvider("ground", GroundClient(dead_url(), "t")), gr.BuiltinProvider(Builtin()))
    assert run(r.search(ASK, 2.0)).result.status == "ok"


def test_the_search_budget_is_inside_the_workers_timeout():
    from synapse.workers import knowledge
    assert gr.SEARCH_BUDGET_S <= knowledge.TIMEOUT - 0.2   # the reply's own hop and the trimming


# ---- from_env ----

def token_file(tmp_path, mode=0o600):
    token = tmp_path / "t"
    token.write_text("secret")
    token.chmod(mode)
    return {"KNOWLEDGE_GROUND_URL": "http://x", "KNOWLEDGE_GROUND_TOKEN_FILE": str(token)}


def test_flag_off_builds_nothing():
    assert gr.from_env(Builtin(), {}) is None


def test_flag_on_needs_a_token_file_and_a_known_fallback(tmp_path):
    with pytest.raises(ValueError, match="TOKEN_FILE"):
        gr.from_env(Builtin(), {"KNOWLEDGE_GROUND_URL": "http://x"})
    env = token_file(tmp_path)
    with pytest.raises(ValueError, match="FALLBACK"):
        gr.from_env(Builtin(), env | {"KNOWLEDGE_GROUND_FALLBACK": "maybe"})
    assert gr.from_env(Builtin(), env).fallback is not None
    assert gr.from_env(Builtin(), env | {"KNOWLEDGE_GROUND_FALLBACK": "none"}).fallback is None


def test_an_open_token_file_is_refused(tmp_path):
    from synapse.providers.secrets import SecretFileError
    with pytest.raises(SecretFileError):
        gr.from_env(Builtin(), token_file(tmp_path, 0o644))


def test_plain_http_is_refused_when_tls_is_required(monkeypatch):
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError):
        GroundClient("http://x", "t")


def test_server_name_is_the_name_the_certificate_is_checked_for():
    seen = []

    def handler(request):
        seen.append(request.extensions.get("sni_hostname"))
        return httpx.Response(200, json={})

    for name in ("egress", None):
        run(GroundClient("https://ground-relay:8720", "t", httpx.MockTransport(handler), server_name=name).capabilities(1.0))
    assert seen == ["egress", None]


def test_server_name_comes_from_the_environment_and_needs_https(tmp_path):
    env = token_file(tmp_path) | {"KNOWLEDGE_GROUND_URL": "https://ground-relay:8720", "KNOWLEDGE_GROUND_SERVER_NAME": "egress"}
    assert gr.from_env(Builtin(), env).primary.client.server_name == "egress"
    with pytest.raises(ValueError, match="https"):
        gr.from_env(Builtin(), env | {"KNOWLEDGE_GROUND_URL": "http://x"})
