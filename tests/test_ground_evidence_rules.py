"""The host's evidence rules beyond the substring (provider-modes spec section 4): the document is routed to the provider, the quote starts and ends on a
word and does not cut a negation off, the document's own audience is held by the caller, a cache hit is checked again, and the lookup is off the loop."""
import logging
import threading

import pytest
from test_ground_evidence import ASK, answer, ids, item, provider, search

from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GRACE_S
from synapse.knowledge.ground.config import Route
from synapse.knowledge.ground.evidence import ApprovedDoc
from synapse.knowledge.ground.mapping import Unavailable, fold
from synapse.knowledge.ground.provider import NONE_UNJUDGED

WIRE = "Wire fees. A SWIFT payment costs 15 pounds. | Wire | 15 |"
NOT = "You will not be charged a fee for SWIFT payments."


def doc(text: str, tags=("fees",), audience="public", scope="shared") -> ApprovedDoc:
    return ApprovedDoc(fold(text), frozenset(tags), audience, scope)


def two(a, t, *, verify="enforce", routes=None, docs=None) -> gr.GroundRouter:
    """a (the primary) and t (the default route's provider, holds everything)."""
    routes = routes or [Route(name="r", scope=["shared"], primary="a", fallback=["t"]), Route(name="g", primary="t")]
    r = gr.GroundRouter({"a": a, "t": t}, routes, verify=verify)
    r.approved = (docs or {"fees": doc(WIRE)}).get
    return r


END = "A SWIFT payment costs 15 pounds."


def T(doc_id: str = "fees") -> gr.RemoteProvider:
    return provider("t", answer(item(END, doc=doc_id, n=2)))


# ---- M1: the document was routed to that provider ----

def test_a_document_scoped_where_the_provider_is_not_routed_is_dropped_for_every_provider():
    cites = answer(item("Mortgage rates are 4 percent.", doc="mortgages"))
    for judges in (False, True):
        r = two(provider("a", cites, judges=judges), T(), docs={"fees": doc(WIRE), "mortgages": doc("Mortgage rates are 4 percent.", ("mortgages",), scope="private")})
        served = search(r)
        assert (served.by, served.primary_error) == ("t", "unverified_evidence")


def test_a_document_whose_tags_no_route_of_the_provider_shares_is_dropped_also_for_a_judging_provider():
    routes = [Route(name="r", tags=["fees"], primary="a"), Route(name="g", primary="t")]
    r = two(provider("a", answer(item("Mortgage rates are 4 percent.", doc="mortgages"))), T(), routes=routes,
            docs={"mortgages": doc("Mortgage rates are 4 percent.", ("mortgages",))})
    with pytest.raises(Unavailable, match="unverified_evidence"):
        search(r)


def test_a_document_routed_by_the_default_route_is_routed_to_its_provider():
    routes = [Route(name="r", tags=["fees"], primary="a"), Route(name="g", primary="t")]
    t = provider("t", answer(item("Mortgage rates are 4 percent.", doc="mortgages")))
    r = two(provider("a", answer(item(END))), t, routes=routes, docs={"mortgages": doc("Mortgage rates are 4 percent.", ("mortgages",))})
    r.routes = [routes[1]]
    assert ids(search(r)) == ["t:mortgages#1"]


def test_log_keeps_an_unrouted_document_and_counts_it(caplog):
    cites = answer(item("Mortgage rates are 4 percent.", doc="mortgages"))
    r = two(provider("a", cites), T(), verify="log", docs={"mortgages": doc("Mortgage rates are 4 percent.", ("mortgages",), scope="private")})
    with caplog.at_level(logging.WARNING):
        served = search(r)
    assert ids(served) == ["a:mortgages#1"] and served.verify == "mismatch" and "not_routed" in caplog.text


# ---- M3: a quote starts and ends on a word, and does not cut a negation off ----

@pytest.mark.parametrize("quote, text", [
    ("fee", "Wire fees. A SWIFT payment costs 15 pounds."),            # part of the word fees
    ("ire fees", "Wire fees. A SWIFT payment costs 15 pounds."),       # starts inside a word
    ("A SWIFT payment cos", "Wire fees. A SWIFT payment costs 15 pounds."),   # ends inside a word
    ("be charged a fee for SWIFT payments.", NOT),                     # starts after the not that decides it
    ("charged a fee for SWIFT payments.", NOT),
    ("a fee for SWIFT payments.", "We never charge a fee for SWIFT payments."),
    ("a fee for SWIFT payments.", "We don't charge a fee for SWIFT payments."),
])
def test_a_quote_that_cuts_a_word_or_a_negation_off_does_not_verify(quote, text):
    r = provider("a", answer(item(quote)))
    with pytest.raises(Unavailable, match="unverified_evidence"):
        search(two(r, T(), docs={"fees": doc(text)}, routes=[Route(name="r", primary="a")]))


@pytest.mark.parametrize("quote, text", [
    (NOT, NOT),                                                        # the whole sentence, negation and all
    ("A fee applies.", "It is not free. A fee applies."),              # the negation is in the sentence before
    ("costs 15 pounds. | Wire | 15 |", WIRE),                          # mid-sentence start with no negation before it
    ("| Wire | 15 |", WIRE),                                           # ends on a pipe, not a word
    ("a fee for SWIFT payments.", "We charge a fee for SWIFT payments."),
])
def test_a_quote_on_word_edges_with_no_negation_before_it_verifies(quote, text):
    assert ids(search(two(provider("a", answer(item(quote))), T(), docs={"fees": doc(text)}))) == ["a:fees#1"]


# ---- M2: rule 2 holds in every mode; an unreadable document says so ----

@pytest.mark.parametrize("verify", ["off", "log", "enforce"])
def test_an_unreadable_document_on_a_tag_route_is_document_unavailable_not_out_of_scope(verify):
    routes = [Route(name="r", tags=["fees"], primary="a", fallback=["t"]), Route(name="g", primary="t")]
    r = two(provider("a", answer(item(END, doc="gone")), judges=False), T(), verify=verify, routes=routes)
    served = search(r)
    assert (served.by, served.primary_error) == ("t", "document_unavailable")


@pytest.mark.parametrize("verify", ["off", "log"])
def test_a_readable_document_outside_the_routes_tags_is_out_of_scope_in_every_mode(verify):
    routes = [Route(name="r", tags=["fees"], primary="a", fallback=["t"]), Route(name="g", primary="t")]
    r = two(provider("a", answer(item(END, doc="o")), judges=False), T(), verify=verify, routes=routes, docs={"o": doc(END, ("service",))})
    assert search(r).primary_error == "out_of_scope"


# ---- m3, m7: a cache hit is checked again ----

def test_a_cache_hit_is_checked_again_so_a_document_changed_in_place_is_not_served_from_the_cache():
    docs = {"fees": doc(WIRE)}
    a = provider("a", answer(item("A SWIFT payment costs 15 pounds.")))
    r = two(a, T(), docs=docs)
    assert search(r).by == "a" and search(r).by == "cache"
    docs["fees"] = doc("Wire fees. A SWIFT payment costs 20 pounds.")
    with pytest.raises(Unavailable, match="unverified_evidence"):
        search(r)
    assert a.calls() == 2   # the stale entry was dropped and the provider asked again


def test_a_document_no_longer_approved_is_not_served_from_the_cache():
    docs = {"fees": doc(WIRE)}
    r = two(provider("a", answer(item("A SWIFT payment costs 15 pounds."))), T(), docs=docs)
    search(r)
    del docs["fees"]
    with pytest.raises(Unavailable):
        search(r)


def test_a_cache_hit_keeps_saying_cached_when_it_is_whole_and_verified():
    r = two(provider("a", answer(item("A SWIFT payment costs 15 pounds."))), T())
    search(r)
    assert search(r).verify == "cached"


def test_in_log_mode_a_cache_hit_still_reports_the_mismatch(caplog):
    r = two(provider("a", answer(item("A SWIFT payment costs 16 pounds."))), T(), verify="log")
    assert search(r).verify == "mismatch"
    with caplog.at_level(logging.WARNING):
        again = search(r)
    assert (again.by, again.verify) == ("cache", "mismatch") and "text_mismatch" in caplog.text


# ---- m2: one lookup per document, off the event loop ----

def test_each_document_is_looked_up_once_per_search_and_not_on_the_loops_thread():
    seen = []

    def lookup(doc_id):
        seen.append((doc_id, threading.current_thread() is threading.main_thread()))
        return doc(WIRE)
    routes = [Route(name="r", tags=["fees"], primary="a", fallback=["t"]), Route(name="g", primary="t")]
    r = two(provider("a", answer(item("A SWIFT payment costs 15 pounds.", n=1), item("| Wire | 15 |", n=2)), judges=False), T(), routes=routes)
    r.approved = lookup
    search(r)
    assert seen == [("fees", False)]


# ---- m4: the document's own audience is held by the caller ----

def test_a_document_the_caller_may_not_read_by_the_hosts_record_is_dropped_whatever_the_provider_labelled_it():
    docs = {"fees": doc(WIRE, audience="verified"), "pub": doc(WIRE)}
    r = two(provider("a", answer(item(END))), T("pub"), docs=docs)
    assert search(r, ASK).primary_error == "unverified_evidence"   # ASK is an unverified caller; the item's labels say public
    verified = gr.Ask(ASK.query, "verified", ASK.tag, ASK.scope, ASK.cfg)
    assert ids(search(two(provider("a", answer(item(END))), T("pub"), docs=docs), verified)) == ["a:fees#1"]


def test_a_document_scoped_to_another_agent_is_dropped_for_this_one():
    r = two(provider("a", answer(item(END))), T("pub"), docs={"fees": doc(WIRE, scope="loans"), "pub": doc(WIRE)}, routes=[Route(name="r", primary="a", fallback=["t"])])
    assert search(r).primary_error == "unverified_evidence"
    loans = gr.Ask(ASK.query, "unverified", ASK.tag, "loans", ASK.cfg, agent="loans")
    assert ids(search(r, loans)) == ["a:fees#1"]


# ---- m1: an unjudged primary's none is never cached (design rule 3); what it costs is bounded by the fallback's own deadline ----

def test_a_slow_unjudged_none_leaves_the_fallback_what_is_left_of_the_search_budget():
    now, deadlines = [0.0], []
    a, t = provider("a", answer(item(END)), judges=False), provider("t", answer(item(END, n=2)))

    async def slow_none(ask, deadline_s, waits=None):
        now[0] += 0.6
        raise Unavailable(NONE_UNJUDGED)

    async def fallback(ask, deadline_s, waits=None):
        deadlines.append(deadline_s)
        return await real(ask, deadline_s, waits)
    real = t.search
    a.search, t.search = slow_none, fallback
    r = two(a, t)
    r.clock = lambda: now[0]
    assert search(r).by == "t"
    assert deadlines == [pytest.approx(3.0 - 0.6 - GRACE_S)] and not any(k[0] == "a" for k in r._cache)
