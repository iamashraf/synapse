"""The three-source TEST grounding files (deploy/grounding.three-source.toml and its host twin): citetrail judges, citemind and citesearch are score
gates that speak for the test only. They load, fit the search budget, route by tag and fall back in order."""
import asyncio

import pytest

from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.config import (
    DEFAULT_FILE,
    check_route_budgets,
    load_grounding,
)
from synapse.knowledge.ground.router import SEARCH_BUDGET_S, from_file
from synapse.knowledge.settings import RetrievalSettings
from tests.test_ground_evidence import ABSENT, answer, docs, item, provider

FILES = [DEFAULT_FILE.with_name("grounding.three-source.toml"), DEFAULT_FILE.with_name("grounding.three-source.host.toml")]
TEXT = "The end."


def ask(tag, query="how do I reset my login") -> gr.Ask:
    return gr.Ask(query, "unverified", tag, "shared", RetrievalSettings(), "")


@pytest.fixture(params=FILES, ids=["container", "host"])
def cfg(request):
    return load_grounding(request.param)


def test_it_names_the_three_providers_with_their_roles_and_is_marked_a_test_config(cfg):
    assert list(cfg.providers) == ["citetrail", "citemind", "citesearch"]
    assert {n: (p.judges, p.speaks) for n, p in cfg.providers.items()} == {"citetrail": (True, True), "citemind": (False, True), "citesearch": (False, True)}
    cs = cfg.providers["citesearch"]
    assert cs.url.endswith(":8740") and cs.peer == "ground-provider-citesearch" and cs.write_secret_file is None   # v0.2: no ingest, read only here
    assert cfg.providers["citemind"].url.endswith(":8730") and cfg.verify_evidence == "enforce"


@pytest.mark.parametrize("f", FILES)
def test_the_file_says_it_is_a_test_config_and_what_speaks_true_needs(f):
    head = f.read_text().split("[providers", 1)[0]
    assert "TEST" in head and "not for production" in head and "red team" in head.lower() and "low_confidence" in head


def test_the_host_file_is_the_container_file_reached_directly():
    host, shipped = (load_grounding(f) for f in reversed(FILES))
    keep = lambda p: p.model_dump(exclude={"url", "secret_file", "write_secret_file", "write_tls_dir"})
    assert {n: keep(p) for n, p in host.providers.items()} == {n: keep(p) for n, p in shipped.providers.items()}
    assert host.route == shipped.route and host.verify_evidence == shipped.verify_evidence


def test_the_route_timeouts_fit_the_search_budget(cfg):
    check_route_budgets(cfg.route, cfg.providers, SEARCH_BUDGET_S, "three-source")   # raises ConfigError when a chain does not fit
    assert [(r.name, r.primary, r.fallback) for r in cfg.route] == [("guides", "citemind", ["citetrail"]), ("fees", "citesearch", ["citetrail"]), ("general", "citetrail", [])]
    assert [r.tags for r in cfg.route] == [["service"], ["fees"], None]


@pytest.mark.parametrize("f", FILES)
def test_the_start_check_builds_the_router_from_the_file(f, tmp_path):
    token = tmp_path / "t"
    token.write_text("bearer-value-123")
    token.chmod(0o600)
    text = "".join(f'secret_file = "{token}"\n' if ln.startswith("secret_file") else ln + "\n" for ln in f.read_text().splitlines()
                   if not ln.startswith(("write_secret_file", "write_tls_dir")))
    (tmp_path / "g.toml").write_text(text.replace("https://", "http://").replace('server_name = "host.containers.internal"\n', ""))
    r = from_file(tmp_path / "g.toml", {}, ingest=False)
    assert set(r.providers) == {"citetrail", "citemind", "citesearch"}


def routed(cfg, bodies=None):
    """The file's routes over three scripted providers; a found says low_confidence false unless a body says otherwise."""
    found = lambda doc: answer(item(TEXT, doc=doc))
    b = {"citetrail": found("any"), "citemind": found("svc"), "citesearch": found("fee")} | (bodies or {})
    ps = {"citetrail": provider("citetrail", b["citetrail"], True), "citemind": provider("citemind", b["citemind"], False),
          "citesearch": provider("citesearch", b["citesearch"], False)}
    r = gr.GroundRouter(ps, cfg.route, verify="enforce")
    r.approved = docs(svc=(TEXT, ["service"]), fee=(TEXT, ["fees"]), any=(TEXT, ["service", "fees", "cards"]))
    return r


@pytest.mark.parametrize("tag,want", [("service", "guides"), ("fees", "fees"), ("cards", "general"), (None, "general"), (("service", "fees"), "general")])
def test_a_question_takes_the_route_its_tags_name_and_an_untyped_or_mixed_one_the_default(cfg, tag, want):
    assert routed(cfg).route_name(ask(tag)) == want


def test_guides_go_to_citemind_and_fees_to_citesearch_when_each_says_low_confidence_false(cfg):
    r = routed(cfg)
    assert asyncio.run(r.search(ask("service"), 6.3)).by == "citemind"
    assert asyncio.run(r.search(ask("fees", "what does a wire cost"), 6.3)).by == "citesearch"
    assert asyncio.run(r.search(ask("cards", "what is my card limit"), 6.3)).by == "citetrail"


def test_each_fallback_is_asked_in_order_when_the_primary_is_down_or_has_no_answer(cfg):
    down = answer(status="none")   # a score gate's none is not final: citetrail is asked
    served = asyncio.run(routed(cfg, bodies={"citemind": down}).search(ask("service"), 6.3))
    assert (served.by, served.primary_error) == ("citetrail", "none_unjudged")
    served = asyncio.run(routed(cfg, bodies={"citesearch": down}).search(ask("fees", "what does a wire cost"), 6.3))
    assert (served.by, served.primary_error) == ("citetrail", "none_unjudged")


def test_a_found_with_no_low_confidence_field_sends_the_question_to_citetrail(cfg):
    """citesearch v0.2 sends the field on no reply, so its found is not used unaided (the 2a review's M4, per reply)."""
    silent = lambda doc: answer(item(TEXT, doc=doc), low_confidence=ABSENT)
    r = routed(cfg, bodies={"citemind": silent("svc"), "citesearch": silent("fee")})
    assert [asyncio.run(r.search(ask(t, q), 6.3)).primary_error for t, q in (("service", "reset login"), ("fees", "wire cost"))] == ["low_unjudged"] * 2
