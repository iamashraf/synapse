"""Review fixes for the provider layer: one test per finding, each written to fail on the code before the fix."""
import asyncio
import gzip
import json
import logging

import httpx
import pytest
from test_ground_provider import (
    ASK,
    LABELS,
    parse,
    provider,
    raw,
    reason_of,
    router,
    run,
)

from synapse.knowledge.ground import mapping
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.mapping import Unavailable, labels_for
from synapse.knowledge.ground.provider import CAPS_REFRESH_S, CAPS_RETRY_S
from synapse.knowledge.settings import RetrievalSettings
from synapse.redteam.ground_fakes import CAPS, FakeProvider, Reply, body, ev


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


@pytest.fixture
def second():
    f = FakeProvider()
    yield f
    f.close()


def ask(query="what does a SWIFT payment cost", tier="unverified", tag=None, agent=""):
    return gr.Ask(query, tier, tag, "shared", RetrievalSettings(), agent)


# ---- M1: a malformed body is Unavailable, never another exception ----

@pytest.mark.parametrize("reason", [["x"], {"a": 1}, 7, None, True])
def test_a_reason_of_any_shape_is_a_final_none_unless_transient(reason):
    g = parse(raw(body("none", **{"reason": reason})), LABELS, 3, False)
    assert g.result.status == "not_in_context"


@pytest.mark.parametrize("item", [{"labels": [[1]]}, {"labels": [{"a": 1}]}, {"tags": [["x"]]}, {"superseded_by": 5}, {"effective_date": 7},
                                  {"title": ["t"]}, {"id": ["x"]}, {"text": 5}, {"sha256": ["0"]}])
def test_an_evidence_item_of_the_wrong_shape_is_unavailable(item):
    with pytest.raises(Unavailable):
        parse(raw(body(evidence=[{**ev(), **item}])), LABELS, 3, False)


def test_a_surprise_exception_inside_parsing_is_still_unavailable(monkeypatch):
    monkeypatch.setattr(mapping, "_passage", lambda *a: {}["missing"])
    assert reason_of(body()) == "schema"


def test_a_non_ascii_retry_after_is_no_hint_and_not_a_crash(fake):
    from synapse.knowledge.ground.client import _retry_after
    # a header is latin-1 on the wire: U+00B2 is "isdigit" but not a number
    assert _retry_after(httpx.Response(429, headers=[(b"Retry-After", "\xb2".encode("latin-1"))])) == 0.0
    assert _retry_after(httpx.Response(429, headers={"Retry-After": "7"})) == 7.0


def test_a_malformed_body_reaches_the_fallback_not_a_503(fake, second):
    fake.reply = Reply(payload=body("none", reason=["x"], evidence=None) | {"evidence": [{"labels": [[1]]}]})
    out = run(router(fake, second).search(ASK, 2.0))
    assert out.by == "second" and out.primary_error == "schema"


# ---- M2: capabilities are required before any evidence is accepted ----

def test_no_evidence_is_taken_while_the_capabilities_will_not_load(fake):
    fake.caps = Reply(500)
    p = provider(fake)
    with pytest.raises(Unavailable, match="caps_unknown"):
        run(p.search(ASK, 2.0))
    assert fake.calls == []


def test_a_failed_capabilities_fetch_is_retried_after_a_pause_not_on_every_call(fake):
    now = [0.0]
    fake.caps = Reply(500)
    p = provider(fake, lambda: now[0])
    for _ in range(2):
        with pytest.raises(Unavailable, match="caps_unknown"):
            run(p.search(ASK, 2.0))
    fake.caps = Reply(payload=CAPS)
    with pytest.raises(Unavailable, match="caps_unknown"):   # inside the pause: no new fetch
        run(p.search(ASK, 2.0))
    now[0] += CAPS_RETRY_S
    assert run(p.search(ASK, 2.0))[0].status == "ok"


def test_the_first_call_waits_for_the_capabilities_inside_its_deadline(fake):
    fake.caps = Reply(payload=CAPS, delay=0.3)
    out = run(provider(fake).search(ASK, 2.0))
    assert out[0].status == "ok" and fake.calls[0][1]["deadline_ms"] < 1750   # the wait came out of the provider's time


def test_capabilities_are_refreshed_and_a_provider_that_turns_ungrounded_stops_being_used(fake):
    now = [0.0]
    p = provider(fake, lambda: now[0])

    async def go():
        await p.search(ASK, 2.0)
        fake.caps = Reply(payload={**CAPS, "provenance": "ungrounded"})
        now[0] += CAPS_REFRESH_S
        await p.search(ask("another question"), 2.0)   # kicks the refresh, off the call path
        await asyncio.sleep(0.5)
        with pytest.raises(Unavailable, match="unsupported"):
            await p.search(ask("a third question"), 2.0)
    run(go())


def test_a_capabilities_body_that_is_too_deep_does_not_end_the_task_silently(fake):
    fake.caps = Reply(raw=b"[" * 100000)
    p = provider(fake)
    run(p.refresh_caps())
    assert p.caps is None


# ---- M3: evidence ids are bounded and namespaced ----

def test_an_id_is_namespaced_by_the_provider_once():
    g = parse(raw(body(evidence=[ev(id="savings-x#0")])), LABELS, 3, False)
    assert g.result.passages[0][0].passage_id == "fake:savings-x#0"
    assert parse(raw(body(evidence=[ev(id="fake:fees@1")])), LABELS, 3, False).result.passages[0][0].passage_id == "fake:fees@1"


@pytest.mark.parametrize("bad", ["a\nstatus=ok", "has space", "x" * 201, "tab\there", "é", "a,b"])
def test_an_id_with_a_forbidden_character_or_length_is_unavailable(bad):
    assert reason_of(body(evidence=[ev(id=bad)])) == "schema"


def test_two_quotes_under_one_id_are_unavailable():
    assert reason_of(body(evidence=[ev(), ev()])) == "schema"


def test_the_namespace_is_the_providers_declared_name_and_a_bad_name_is_unusable(fake):
    fake.caps = Reply(payload={**CAPS, "provider": {"name": "Bad Name!", "version": "1"}})
    with pytest.raises(Unavailable, match="unsupported"):
        run(provider(fake).search(ASK, 1.0))
    fake.caps = Reply(payload={**CAPS, "provider": {"name": "citetrail", "version": "1"}})
    fake.reply = Reply(payload=body(evidence=[ev(id="fees-cards@2026")]))
    assert run(provider(fake).search(ASK, 1.0))[0].passages[0][0].passage_id == "citetrail:fees-cards@2026"


# ---- M4: a result is cached under the tags that were sent ----

def test_a_result_is_not_served_after_the_declared_tags_change(fake):
    r = router(fake)
    a = ask(tag=("fees",))
    run(r.search(a, 2.0))
    assert fake.calls[0][1]["tags"] == ["fees"]
    run(r.search(a, 2.0))
    assert len(fake.calls) == 1
    fake.caps = Reply(payload={**CAPS, "tags": []})
    run(r.providers["ground"].refresh_caps())
    run(r.search(a, 2.0))   # the filter is gone: the old, filtered result is not this one
    assert len(fake.calls) == 2 and "tags" not in fake.calls[1][1]


# ---- (a) agent labels ----

def test_labels_are_the_tier_and_the_agent():
    assert labels_for("unverified", "") == ("public",)
    assert labels_for("verified", "") == ("public", "verified")
    assert labels_for("unverified", "cards_help") == ("public", "agent:cards_help")
    assert labels_for("verified", "cards_help") == ("public", "verified", "agent:cards_help")


def test_the_request_names_the_agent_and_a_document_of_another_agent_is_refused(fake):
    p = provider(fake)
    fake.reply = Reply(payload=body(evidence=[ev(labels=("public", "agent:cards_help"))]))
    assert run(p.search(ask(agent="cards_help"), 1.0))[0].status == "ok"
    assert fake.calls[0][1]["labels"] == ["public", "agent:cards_help"]
    fake.reply = Reply(payload=body(evidence=[ev(labels=("public", "agent:loans_help"))]))
    with pytest.raises(Unavailable, match="labels"):
        run(p.search(ask("another question", agent="cards_help"), 1.0))
    with pytest.raises(Unavailable, match="labels"):   # an agent-scoped document never reaches a call with no agent label
        run(p.search(ask("a third question"), 1.0))


def test_the_cache_does_not_share_an_answer_between_agents(fake):
    r = router(fake)
    run(r.search(ask(agent="cards_help"), 2.0))
    run(r.search(ask(agent="loans_help"), 2.0))
    run(r.search(ask(agent="cards_help"), 2.0))
    assert len(fake.calls) == 2


# ---- (b) config errors and the query limit ----

@pytest.mark.parametrize("status", [401, 404, 422])
def test_a_refused_request_is_a_config_error_loud_and_never_cached(fake, second, status, caplog):
    fake.reply = Reply(status)
    r = router(fake, second)
    caplog.set_level(logging.DEBUG)
    outs = [run(r.search(ASK, 2.0)) for _ in range(2)]
    assert [(o.by, o.primary_error) for o in outs] == [("second", f"config_http_{status}"), ("cache", f"config_http_{status}")]   # the fallback's answer is cached, the refusal never
    assert len(fake.calls) == 2 and {k[0] for k in r._cache} == {"second"}
    assert [x.levelno for x in caplog.records if "config_http" in x.getMessage()] == [logging.ERROR] * 2


def test_an_outage_is_logged_as_a_warning_not_an_error(fake, second, caplog):
    fake.reply = Reply(503)
    caplog.set_level(logging.DEBUG)
    run(router(fake, second).search(ASK, 2.0))
    assert [x.levelno for x in caplog.records if "code=http_503" in x.getMessage()] == [logging.WARNING]


def test_a_query_over_the_providers_limit_is_refused_locally_never_truncated(fake, second):
    fake.caps = Reply(payload={**CAPS, "limits": {"max_query_chars": 20}})
    with pytest.raises(Unavailable, match="query_too_long"):
        run(router(fake, second).search(ask("q" * 21), 2.0))
    assert fake.calls == [] and second.calls == []   # a final refusal: no fallback is asked, and the breaker is untouched
    assert run(router(fake).providers["ground"].search(ask("q" * 20), 1.0))[0].status == "ok"


# ---- minor findings ----

def test_one_huge_evidence_item_is_refused(fake):
    big = "word " * (mapping.MAX_ITEM_CHARS // 5 + 10)
    assert reason_of(body(evidence=[ev(text=big)])) == "oversize"


def test_a_compressed_reply_is_refused(fake):
    fake.reply = Reply(raw=gzip.compress(json.dumps(body()).encode()), headers={"Content-Encoding": "gzip"})
    with pytest.raises(Unavailable, match="encoding"):
        run(provider(fake).search(ASK, 1.0))


def test_a_provider_that_fails_in_the_probe_window_keeps_the_fallback_answering(fake, second):
    fake.reply = Reply(503)
    r = router(fake, second)
    assert [run(r.search(ask(f"question number {i}"), 2.0)).by for i in range(5)] == ["second"] * 5


def test_with_no_fallback_the_primary_has_the_whole_budget_less_the_grace(fake):
    run(router(fake).search(ASK, 1.0))
    assert 400 < fake.calls[0][1]["deadline_ms"] <= 450   # 0.9 s, less 0.5 s, but never under half


def test_closing_the_client_is_safe_twice(fake):
    r = router(fake)
    run(r.search(ASK, 1.0))
    run(r.aclose())
    run(r.aclose())


def test_the_ask_has_no_edition_until_search_carries_one():
    assert ASK.as_of is None


# ---- the index version is refreshed, so the cache cannot outlive a corpus change by long ----

def test_a_changed_index_version_is_noticed_within_the_refresh_interval(fake):
    now = [0.0]
    r = router(fake, clock=lambda: now[0])

    async def go():
        await r.search(ASK, 2.0)
        await r.search(ASK, 2.0)
        assert len(fake.calls) == 1   # cached
        fake.caps = Reply(payload={**CAPS, "index_version": "v2"})
        fake.reply = Reply(payload=body(index_version="v2"))
        now[0] += CAPS_REFRESH_S
        await r.search(ASK, 2.0)   # this one may still be served from the cache; it starts the refresh
        await asyncio.sleep(0.5)
        await r.search(ASK, 2.0)
        assert len(fake.calls) == 2   # the new version is another key: the provider was asked again
    run(go())


def test_the_refresh_is_not_started_twice_and_not_before_it_is_due(fake):
    now = [0.0]
    r = router(fake, clock=lambda: now[0])
    seen = []
    real = fake.caps

    async def go():
        await r.search(ASK, 2.0)
        for _ in range(3):
            await r.search(ASK, 2.0)
        assert r.providers["ground"]._refresh is None   # nothing due yet
        now[0] += CAPS_REFRESH_S
        await r.search(ASK, 2.0)
        first = r.providers["ground"]._refresh
        await r.search(ASK, 2.0)
        seen.append(r.providers["ground"]._refresh is first)
        await asyncio.sleep(0.3)
    run(go())
    assert seen == [True] and real is fake.caps


def test_a_query_inside_a_providers_larger_limit_is_not_refused(fake):
    fake.caps = Reply(payload={**CAPS, "limits": {"max_query_chars": 500}})
    assert run(router(fake).providers["ground"].search(ask("q" * 300), 1.0))[0].status == "ok"


# ---- review: a non-Unavailable error and missing client certificates ----

def test_a_surprise_error_from_the_client_is_an_outage_that_reaches_the_fallback(fake, second, monkeypatch, caplog):
    r = router(fake, second)

    async def boom(*a, **kw):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(r.providers["ground"].client, "ground", boom)
    caplog.set_level(logging.DEBUG)
    out = run(r.search(ASK, 2.0))
    assert (out.by, out.primary_error) == ("second", "error") and r.providers["ground"].breaker.failures == 1
    assert [x.levelno for x in caplog.records if "code=error" in x.getMessage()] == [logging.ERROR]
    assert "secret detail" not in caplog.text


def test_a_surprise_error_with_no_fallback_is_unavailable_not_an_escape(fake, monkeypatch):
    r = router(fake)

    async def boom(*a, **kw):
        raise RuntimeError

    monkeypatch.setattr(r.providers["ground"].client, "ground", boom)
    with pytest.raises(Unavailable, match="error"):
        run(r.search(ASK, 2.0))


def test_a_surprise_error_in_a_capabilities_refresh_never_raises(fake, monkeypatch, caplog):
    p = provider(fake)

    async def boom(*a, **kw):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(p.client, "capabilities", boom)
    run(p.refresh_caps())
    assert p.caps is None and "code=error" in caplog.text and "secret detail" not in caplog.text


def test_missing_client_certificates_are_logged_as_tls_config_not_json(fake, monkeypatch, caplog):
    p = provider(fake)

    def no_certs(self):
        raise ValueError("no client certificates")
    monkeypatch.setattr(GroundClient, "_client", no_certs)
    run(p.refresh_caps())
    assert "code=config_tls" in caplog.text and "code=json" not in caplog.text
    with pytest.raises(Unavailable, match="config_tls"):
        run(p.client.ground("q", "unverified", "", 1.0, top_k=3, tags=[], as_of=None, prefix="fake"))


def test_nothing_in_the_package_imports_a_module_that_lives_only_in_tests():
    import re
    from pathlib import Path
    root = Path(gr.__file__).resolve().parents[2]   # the synapse package
    files = list(root.rglob("*.py"))
    assert len(files) > 50   # a scan of an empty listing proves nothing (tests/test_scan_canary.py)
    bad = [str(p.relative_to(root)) for p in files if re.search(r"^\s*(from|import) (ground_fakes|knowledge_fakes)\b", p.read_text(encoding="utf-8"), re.M)]
    assert bad == []
    assert (root / "redteam" / "ground_fakes.py").exists() and not (root.parent / "tests" / "ground_fakes.py").exists()
