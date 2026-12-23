"""Host rules for a provider's evidence: it is checked against the approved documents (verify_evidence: off, log, enforce), and a provider
that does not judge (judges = false) has its none, its low-confidence found and its out-of-type evidence set aside for the fallback."""
import asyncio
import hashlib
import logging

import httpx
import pytest

from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import Route, load_grounding
from synapse.knowledge.ground.evidence import ApprovedDoc
from synapse.knowledge.ground.mapping import Unavailable, fold, normalise
from synapse.knowledge.settings import RetrievalSettings

CANARY = "CANARYTEXT5527"
ZW, ZWJ, BOM, FI = chr(0x200B), chr(0x200D), chr(0xFEFF), chr(0xFB01)   # zero-width space and joiner, byte order mark, the fi ligature
WIDE = "".join(chr(ord(c) + 0xFEE0) if c.isalnum() else c for c in "Fee 25 pounds")   # full-width letters and digits
ASK = gr.Ask("what does a wire cost", "unverified", "fees", "shared", RetrievalSettings(), "")
APPROVED = "Wire fees. A SWIFT payment costs 15 pounds. | Wire | 15 |\n| Card | 0 |\nThe end."


def item(text: str, doc: str = "fees", n: int = 1) -> dict:
    t = normalise(text)
    return {"id": f"{doc}#{n}", "text": text, "document_id": doc, "title": "Fees", "labels": ["public"], "effective_date": "2026-01-01",
            "superseded_by": None, "sha256": hashlib.sha256(t.encode()).hexdigest(), "heading_path": "Fees", "tags": ["fees"]}


ABSENT = object()   # a reply that carries no low_confidence field at all (citesearch v0.2; citemind on a confident answer)


def answer(*items, status="found", **flags) -> dict:
    """A found reply carries low_confidence false unless told otherwise (a provider that sends the explicit boolean); low_confidence=ABSENT leaves the field out."""
    flags = ({"low_confidence": False} if status == "found" else {}) | flags
    flags = {k: v for k, v in flags.items() if v is not ABSENT}
    return {"status": status, "evidence": list(items) if status == "found" else [], "index_version": "v1", "provider": {"name": "x", "version": "1"}, **flags}


def provider(name: str, body: dict, judges: bool = True) -> gr.RemoteProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json={"contract": "0.1.0", "provider": {"name": name, "version": "1"}, "provenance": "quotable", "tags": ["fees"],
                                             "limits": {"max_query_chars": 300}})
        handler.calls += 1
        return httpx.Response(200, json=body)
    handler.calls = 0
    p = gr.RemoteProvider(name, GroundClient("http://x.local", "t", transport=httpx.MockTransport(handler)), judges=judges)
    p.calls = lambda: handler.calls
    return p


def docs(**by_id):
    """A host lookup: id -> ApprovedDoc(folded body, tags); an id not given is unknown (withdrawn, stale or never approved)."""
    table = {i: ApprovedDoc(fold(t), frozenset(tags)) for i, (t, tags) in by_id.items()}
    return table.get


def router(*providers, verify="enforce", tags=None, lookup=None) -> gr.GroundRouter:
    names = [p.name for p in providers]
    routes = [Route(name="r", tags=tags, primary=names[0], fallback=names[1:])] + ([Route(name="general", primary=names[0])] if tags else [])
    r = gr.GroundRouter({p.name: p for p in providers}, routes, verify=verify)
    r.approved = lookup or docs(fees=(APPROVED, ["fees"]))
    return r


def search(r: gr.GroundRouter, ask=ASK):
    return asyncio.run(r.search(ask, 3.0))


def ids(served) -> list[str]:
    return [p.passage_id for p, _ in served.result.passages]


# ---- the same normalisation as the contract ----

@pytest.mark.parametrize("evidence, approved", [
    ("A SWIFT payment costs 15 pounds.", APPROVED),
    ("costs 15 pounds. | Wire | 15 |", APPROVED),                      # starts and ends mid-sentence
    ("The end.", APPROVED),
    ("the official final fee", f"the official {FI}nal fee"),            # ligature in the document
    (f"the official {FI}nal fee", "the official final fee"),            # ligature in the evidence
    ("Fee 25 pounds", WIDE),                                           # full-width in the document
    (f"fee{ZW}s are 5", "fees are 5"),                                  # zero-width space in the evidence
    ("fees are 5", f"fee{ZW}s a{ZWJ}re 5{BOM}"),                        # zero-width and format characters in the document
    ("fees  are\n5", "fees are 5"),                                    # whitespace
    ("| Wire | 15 |\n| Card | 0 |", APPROVED),                        # table rows keep their pipes
])
def test_evidence_that_is_part_of_the_approved_text_passes(evidence, approved):
    r = router(provider("a", answer(item(evidence))), lookup=docs(fees=(approved, ["fees"])))
    assert ids(search(r)) == ["a:fees#1"]


@pytest.mark.parametrize("evidence", ["Wire 15 Card 0", "A SWIFT payment costs 16 pounds.", "wire fees a swift payment", "x"])
def test_evidence_that_is_not_part_of_the_approved_text_fails_in_enforce(evidence):
    r = router(provider("a", answer(item(evidence))))
    with pytest.raises(Unavailable, match="unverified_evidence"):
        search(r)


def test_a_text_of_format_characters_only_is_not_a_quote_of_anything():
    r = router(provider("a", answer(item(ZW + ZWJ))))
    with pytest.raises(Unavailable, match="unverified_evidence"):
        search(r)


def test_fold_is_normalise_without_format_characters():
    assert fold(f"A{ZW} {FI}x\n" + chr(0xFF11)) == "A fix 1"
    assert normalise(f"a{ZW}b") == f"a{ZW}b"   # the contract's own rule is untouched: its sha256 is over this


# ---- the three modes ----

def test_log_keeps_a_failing_item_and_logs_counts_and_ids_never_text(caplog):
    r = router(provider("a", answer(item(f"{CANARY} not in the document"), item("The end.", n=2))), verify="log")
    with caplog.at_level(logging.INFO):
        served = search(r)
    assert ids(served) == ["a:fees#1", "a:fees#2"] and served.verify == "mismatch"
    assert "verify=log" in caplog.text and "failed=1" in caplog.text and "text_mismatch" in caplog.text and CANARY not in caplog.text


def test_enforce_drops_the_failing_item_keeps_the_rest_and_does_not_cache_a_partial_answer(caplog):
    p = provider("a", answer(item(f"{CANARY} not in the document"), item("The end.", n=2)))
    r = router(p)
    with caplog.at_level(logging.ERROR):
        served = search(r)
    assert ids(served) == ["a:fees#2"] and served.verify == "dropped"
    assert CANARY not in caplog.text and any(rec.levelno == logging.ERROR for rec in caplog.records)
    assert search(r).by == "a" and p.calls() == 2   # asked again: a screened answer is never cached


def test_a_whole_verified_answer_is_cached_and_says_so():
    p = provider("a", answer(item("The end.")))
    r = router(p)
    assert search(r).verify == "ok"
    again = search(r)
    assert again.by == "cache" and again.verify == "cached" and p.calls() == 1


def test_off_reads_no_document():
    seen = []
    r = router(provider("a", answer(item("not there at all"))), verify="off", lookup=lambda i: seen.append(i))
    assert ids(search(r)) == ["a:fees#1"] and seen == []


def test_an_unreadable_document_fails_in_enforce_with_its_reason_and_is_kept_in_log(caplog):
    with caplog.at_level(logging.WARNING):
        r = router(provider("a", answer(item("The end.", doc="gone"))), verify="log")   # withdrawn, stale or never approved: the host cannot read it
        assert ids(search(r)) == ["a:gone#1"]
        r = router(provider("a", answer(item("The end.", doc="gone"))), verify="enforce")
        with pytest.raises(Unavailable, match="unverified_evidence"):
            search(r)
    assert "document_unavailable" in caplog.text


def test_a_router_with_no_lookup_cannot_read_any_document():
    r = router(provider("a", answer(item("The end."))))
    r.approved = None
    with pytest.raises(Unavailable, match="unverified_evidence"):
        search(r)


def test_when_nothing_verifies_the_fallback_is_asked_and_the_failure_is_the_primary_error():
    r = router(provider("a", answer(item("not there"))), provider("b", answer(item("The end.", n=2))))
    served = search(r)
    assert (served.by, served.primary_error, ids(served)) == ("b", "unverified_evidence", ["b:fees#2"])


def test_a_none_has_nothing_to_verify():
    r = router(provider("a", answer(status="none")))
    assert search(r).result.status == "not_in_context"


def test_the_config_key_defaults_to_log_takes_three_values_and_reaches_the_router(tmp_path):
    token = tmp_path / "t"
    token.write_text("bearer-value-123")
    token.chmod(0o600)
    f = tmp_path / "g.toml"

    def load(extra: str):
        f.write_text(f'{extra}\n[providers.a]\nurl = "http://a.local:1"\nsecret_file = "{token}"\njudges = true\n[[route]]\nprimary = "a"\n')
        return load_grounding(f)
    assert load("").verify_evidence == "log"
    for mode in ("off", "log", "enforce"):
        assert load(f'verify_evidence = "{mode}"').verify_evidence == mode
    with pytest.raises(Exception, match="verify_evidence"):
        load('verify_evidence = "strict"')
    load('verify_evidence = "enforce"')
    assert gr.from_file(f).verify == "enforce"


# ---- a provider that does not judge ----

def test_its_none_is_not_final_and_not_cached_the_fallback_is_asked():
    a, b = provider("a", answer(status="none"), judges=False), provider("b", answer(item("The end.", n=2)))
    r = router(a, b)
    served = search(r)
    assert (served.by, served.primary_error) == ("b", "none_unjudged")
    assert not any(k[0] == "a" for k in r._cache)
    assert search(r).by == "cache" and a.calls() == 2   # the fallback's answer is cached under its own name; the unjudged primary is asked again


def test_a_judging_fallbacks_none_is_the_refusal_after_an_unjudged_none():
    r = router(provider("a", answer(status="none"), judges=False), provider("b", answer(status="none")))
    assert search(r).result.status == "not_in_context"


def test_with_no_fallback_its_none_is_a_none_as_today_but_not_cached():
    a = provider("a", answer(status="none"), judges=False)
    r = router(a)
    assert search(r).result.status == "not_in_context" and search(r).by == "a" and not r._cache


def test_a_judging_providers_none_is_final_and_cached():
    a, b = provider("a", answer(status="none")), provider("b", answer(item("The end.")))
    r = router(a, b)
    assert search(r).result.status == "not_in_context" and search(r).by == "cache" and b.calls() == 0


def test_an_unjudged_none_that_is_the_last_of_a_chain_is_unavailable_never_a_refusal():
    down = provider("a", answer(item("The end.")), judges=False)
    down.client._transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"contract": "0.1.0", "provider": {"name": "a"}, "provenance": "quotable"}) if req.url.path.endswith("capabilities") else httpx.Response(503))
    r = router(down, provider("b", answer(status="none"), judges=False))
    with pytest.raises(Unavailable, match="none_unjudged"):
        search(r)


@pytest.mark.parametrize("flag", ["low_confidence", "degraded"])
def test_its_low_confidence_or_degraded_found_is_not_used_the_fallback_is_asked(flag):
    a, b = provider("a", answer(item("The end."), **{flag: True}), judges=False), provider("b", answer(item("The end.", n=2)))
    r = router(a, b)
    served = search(r)
    assert (served.by, served.primary_error, ids(served)) == ("b", "low_unjudged", ["b:fees#2"])
    assert not any(k[0] == "a" for k in r._cache)


def test_its_low_confidence_found_with_no_fallback_is_unavailable():
    r = router(provider("a", answer(item("The end."), low_confidence=True), judges=False))
    with pytest.raises(Unavailable, match="low_unjudged"):
        search(r)


def test_a_judging_providers_low_confidence_found_is_still_served_at_the_gate():
    served = search(router(provider("a", answer(item("The end."), low_confidence=True))))
    assert ids(served) == ["a:fees#1"] and served.result.gate_score < 1.0


def test_an_unjudged_confident_found_is_served():
    assert ids(search(router(provider("a", answer(item("The end.")), judges=False)))) == ["a:fees#1"]


@pytest.mark.parametrize("flags", [{"low_confidence": ABSENT}, {"low_confidence": ABSENT, "degraded": False}])
def test_an_unjudged_found_that_carries_no_low_confidence_field_is_low_so_the_fallback_is_asked(flags):
    """citesearch v0.2 sends none: silence is not confidence, per reply."""
    a, b = provider("a", answer(item("The end."), **flags), judges=False), provider("b", answer(item("The end.", n=2)))
    r = router(a, b)
    served = search(r)
    assert (served.by, served.primary_error, ids(served)) == ("b", "low_unjudged", ["b:fees#2"])
    assert not any(k[0] == "a" for k in r._cache)
    with pytest.raises(Unavailable, match="low_unjudged"):
        search(router(provider("a", answer(item("The end."), **flags), judges=False)))


def test_a_citemind_shaped_confident_found_has_no_field_so_the_fallback_is_asked():
    """Real citemind sends low_confidence only when true (asked 2026-12-23 to always send it): pins the gap until it ships."""
    a, b = provider("a", answer(item("The end."), low_confidence=ABSENT), judges=False), provider("b", answer(item("The end.", n=2)))
    served = search(router(a, b))
    assert (served.by, served.primary_error) == ("b", "low_unjudged")


def test_a_provider_that_sends_the_explicit_boolean_false_is_used():
    assert ids(search(router(provider("a", answer(item("The end."), low_confidence=False), judges=False)))) == ["a:fees#1"]


def test_a_judging_provider_needs_no_low_confidence_field():
    assert ids(search(router(provider("a", answer(item("The end."), low_confidence=ABSENT), judges=True)))) == ["a:fees#1"]


def test_evidence_of_a_document_with_none_of_the_routes_tags_is_dropped_for_an_unjudged_provider():
    ev = answer(item("The end.", doc="fees"), item("hello there", doc="other", n=2))
    r = router(provider("a", ev, judges=False), tags=["fees"], lookup=docs(fees=(APPROVED, ["fees", "cards"]), other=("hello there", ["service"])))
    assert ids(search(r)) == ["a:fees#1"]
    assert not r._cache   # a screened answer is not cached


def test_when_nothing_is_in_scope_that_provider_is_unavailable_and_the_fallback_is_asked():
    ev = answer(item("hello there", doc="other"))
    r = router(provider("a", ev, judges=False), provider("b", answer(item("The end.", n=2))), tags=["fees"],
               lookup=docs(fees=(APPROVED, ["fees"]), other=("hello there", ["service"])))
    served = search(r)
    assert (served.by, served.primary_error) == ("b", "out_of_scope")


def test_the_host_decides_the_tags_not_the_provider():
    ev = answer(item("hello there", doc="other"))   # the provider says tags=["fees"]; the host's own document says service
    r = router(provider("a", ev, judges=False), tags=["fees"], lookup=docs(other=("hello there", ["service"])))
    with pytest.raises(Unavailable, match="out_of_scope"):
        search(r)


def test_scope_is_not_asked_of_a_judging_provider_nor_of_an_untyped_route():
    ev = answer(item("hello there", doc="other"))
    other = docs(other=("hello there", ["service"]))
    assert ids(search(router(provider("a", ev), tags=["fees"], lookup=other))) == ["a:other#1"]
    assert ids(search(router(provider("a", ev, judges=False), lookup=other))) == ["a:other#1"]
