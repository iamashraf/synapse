"""Contract v0.4 on the read path: a shed 503, past-period asks (as_of, include_superseded) and the superseded editions a default ask never gets.
Content is a runbook with two editions, so no provider type or domain is assumed."""
import asyncio
import time
from datetime import date

import pytest

from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import Route
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.settings import RetrievalSettings
from synapse.redteam.ground_fakes import CAPS, FakeProvider, Reply, body, ev

ASK = gr.Ask("how do I restart the worker", "unverified", None, "shared", RetrievalSettings())
V1 = ev("fake:runbook-v1", "Restart the worker.", document_id="runbook-v1", effective_date="2026-01-01", superseded_by="runbook-v2", valid_until="2026-06-01")
V2 = ev("fake:runbook-v2", "Drain, then restart the worker.", document_id="runbook-v2", effective_date="2026-06-01")


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


def supports(fake, **flags):
    fake.caps = Reply(payload=CAPS | {"supports": flags})


def provider(fake, clock=time.monotonic, **kw) -> gr.RemoteProvider:
    return gr.RemoteProvider("ground", GroundClient(fake.url, "secret-token"), clock, judges=True, **kw)


def run(coro):
    return asyncio.run(coro)


def shed(retry_after=None, code="overloaded") -> Reply:
    return Reply(503, {"error": code}, headers={"Retry-After": retry_after} if retry_after else {})


def test_a_shed_503_skips_the_provider_until_retry_after_and_never_counts_as_a_failure(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0])
    fake.reply = shed("7")
    for _ in range(5):
        with pytest.raises(Unavailable, match="overloaded"):
            run(p.search(ASK, 1.0))
        now[0] += 1.0
    assert len(fake.calls) == 1 and p.breaker.failures == 0   # skipped without a call, and never a failure
    now[0] += 5.0
    fake.reply = Reply()
    assert run(p.search(ASK, 1.0))[0].status == "ok" and len(fake.calls) == 2


def test_a_shed_503_without_a_usable_retry_after_falls_through_with_no_skip_and_no_failure(fake):
    p = provider(fake)
    for header in (None, "Wed, 21 Oct 2026 07:28:00 GMT", "abc"):
        fake.reply = shed(header)
        with pytest.raises(Unavailable, match="overloaded"):
            run(p.search(ASK, 1.0))
    assert len(fake.calls) == 3 and p.breaker.failures == 0


def test_a_retry_after_is_capped_at_300_seconds(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0])
    fake.reply = shed("99999")
    with pytest.raises(Unavailable, match="overloaded"):
        run(p.search(ASK, 1.0))
    assert p.shed_until == pytest.approx(400.0, abs=1.0)


@pytest.mark.parametrize("reply", [Reply(503), shed(code="unavailable"), Reply(503, raw=b"not json"), Reply(503, [1, 2])])
def test_any_other_503_is_still_a_breaker_failure(fake, reply):
    p = provider(fake)
    fake.reply = reply
    with pytest.raises(Unavailable, match="http_503"):
        run(p.search(ASK, 1.0))
    assert p.breaker.failures == 1


def test_a_shed_reply_to_the_half_open_probe_neither_closes_nor_re_opens_the_breaker(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0], breaker_threshold=1, breaker_cooldown_s=10.0)
    fake.reply = Reply(500)
    with pytest.raises(Unavailable):
        run(p.search(ASK, 1.0))
    now[0] += 11.0
    assert p.breaker.state() == "half_open"
    fake.reply = shed()
    with pytest.raises(Unavailable, match="overloaded"):
        run(p.search(ASK, 1.0))
    assert p.breaker.state() == "half_open" and p.breaker.failures == 1   # the probe slot is free again: the next call is the probe
    fake.reply = Reply()
    assert run(p.search(ASK, 1.0))[0].status == "ok" and p.breaker.state() == "closed"


def test_the_router_falls_through_to_the_fallback_on_a_shed_reply(fake):
    other = FakeProvider()
    try:
        a, b = provider(fake), gr.RemoteProvider("other", GroundClient(other.url, "secret-token"), judges=True)
        fake.reply = shed("5")
        r = gr.GroundRouter({"ground": a, "other": b}, [Route(primary="ground", fallback=["other"])])
        served = run(r.search(ASK, 3.0))
        assert served.by == "other" and served.primary_error == "overloaded" and a.breaker.failures == 0
    finally:
        other.close()


def test_a_date_goes_to_a_provider_that_takes_it_and_never_with_include_superseded(fake):
    supports(fake, as_of=True, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V2]))
    run(provider(fake).search(_past(as_of=date(2026, 7, 1)), 1.0))
    sent = fake.calls[0][1]
    assert sent["as_of"] == "2026-07-01" and "include_superseded" not in sent and None not in sent.values()


def _past(**kw) -> gr.Ask:
    return gr.Ask(ASK.query, ASK.tier, ASK.tag, ASK.scope, ASK.cfg, **kw)


def test_a_date_goes_as_a_range_to_a_provider_that_keeps_history_but_does_not_date_it(fake):
    supports(fake, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V1, V2]))
    got, _ = run(provider(fake).search(_past(as_of=date(2026, 3, 1)), 1.0))
    assert fake.calls[0][1]["include_superseded"] is True and "as_of" not in fake.calls[0][1]
    assert [p.doc_id for p, _ in got.passages] == ["runbook-v1"]   # in force on that day: v1 until 2026-06-01, v2 not yet


def test_the_end_of_an_old_edition_is_exclusive(fake):
    supports(fake, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V1, V2]))
    got, _ = run(provider(fake).search(_past(as_of=date(2026, 6, 1)), 1.0))
    assert [p.doc_id for p, _ in got.passages] == ["runbook-v2"]


def test_an_old_edition_with_no_end_date_is_never_in_force_on_a_date(fake):
    supports(fake, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V1 | {"valid_until": None}]))
    with pytest.raises(Unavailable, match="out_of_range"):
        run(provider(fake).search(_past(as_of=date(2026, 3, 1)), 1.0))


def test_a_provider_with_no_history_answers_a_date_from_what_it_has_and_a_range_ask_not_at_all(fake):
    supports(fake)
    fake.reply = Reply(payload=body(evidence=[V2]))
    p = provider(fake)
    assert run(p.search(_past(as_of=date(2026, 7, 1)), 1.0))[0].status == "ok"
    assert fake.calls[0][1].keys().isdisjoint({"as_of", "include_superseded"})
    with pytest.raises(Unavailable, match="out_of_range"):   # v2 did not exist in March: no edition on file answers that day
        run(p.search(_past(as_of=date(2026, 3, 1)), 1.0))
    with pytest.raises(Unavailable, match="past_unsupported"):
        run(p.search(_past(include_superseded=True), 1.0))
    assert len(fake.calls) == 2   # the unsupported ask never reached the provider


def test_an_old_edition_in_a_default_reply_is_refused_and_a_past_ask_may_have_it(fake):
    supports(fake, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V1]))
    p = provider(fake)
    with pytest.raises(Unavailable, match="currency"):
        run(p.search(ASK, 1.0))
    assert run(p.search(_past(include_superseded=True), 1.0))[0].status == "ok"


def test_the_cache_key_separates_a_past_ask_from_a_default_one(fake):
    r = gr.GroundRouter({"ground": provider(fake)}, [Route(primary="ground")])
    p = r.providers["ground"]
    assert len({r._key(p, ASK), r._key(p, _past(include_superseded=True)), r._key(p, _past(as_of=date(2026, 3, 1)))}) == 3
    assert r._key(p, ASK) == r._key(p, _past(include_superseded=False))


def test_a_superseded_edition_is_served_to_a_past_ask_and_never_to_a_default_one(fake):
    supports(fake, include_superseded=True)
    r = gr.GroundRouter({"ground": provider(fake)}, [Route(primary="ground")])
    r.superseded = lambda: frozenset({"runbook-v1"})
    fake.reply = Reply(payload=body(evidence=[V1 | {"superseded_by": None}]))   # a provider that lost the link: the host's own table still holds
    with pytest.raises(Unavailable, match="withdrawn_evidence"):
        run(r.search(ASK, 3.0))
    assert run(r.search(_past(include_superseded=True), 3.0)).result.status == "ok"
    r.withdrawn = lambda: frozenset({"runbook-v1"})   # a withdrawn one is never served, past or not
    with pytest.raises(Unavailable, match="withdrawn_evidence"):
        run(r.search(_past(include_superseded=True), 3.0))
