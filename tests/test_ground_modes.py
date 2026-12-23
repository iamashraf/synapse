"""Grounding modes and typed routes: the new keys of deploy/grounding.toml, the all-tags matching rule, single mode and the route budget."""
import re

import pytest

from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.breaker import Breaker
from synapse.knowledge.ground.config import (
    BREAKER_COOLDOWN_S,
    BREAKER_THRESHOLD,
    DEFAULT_FILE,
    Route,
    check_route_budgets,
    load_grounding,
)
from synapse.knowledge.ground.router import SEARCH_BUDGET_S, from_file
from synapse.knowledge.settings import RetrievalSettings
from synapse.providers.secrets import ConfigError

HOST_FILE = DEFAULT_FILE.with_name("grounding.host.toml")

HEAD = """
[providers.citetrail]
url = "http://trail.local:8720"
secret_file = "{token}"
timeout_s = 3.0
judges = true

[providers.citemind]
url = "http://mind.local:8730"
secret_file = "{token}"
timeout_s = 0.5

[providers.citesearch]
url = "http://search.local:8740"
secret_file = "{token}"
timeout_s = 1.0
"""
THREE = HEAD + """
[[route]]
name = "guides"
tags = ["service"]
primary = "citemind"
fallback = ["citetrail"]

[[route]]
name = "fees"
tags = ["fees"]
primary = "citesearch"
fallback = ["citetrail"]

[[route]]
name = "general"
primary = "citetrail"
"""


@pytest.fixture
def token(tmp_path):
    t = tmp_path / "token"
    t.write_text("bearer-value-123")
    t.chmod(0o600)
    return t


def put(tmp_path, token, text):
    f = tmp_path / "grounding.toml"
    f.write_text(text.replace("{token}", str(token)))
    return f


def refusal(tmp_path, token, text, build=False) -> str:
    f = put(tmp_path, token, text)
    with pytest.raises(ConfigError) as e:
        from_file(f) if build else load_grounding(f)
    return str(e.value)


# ---- keys and their defaults ----

def test_every_new_key_defaults_to_todays_behaviour(tmp_path, token):
    cfg = load_grounding(put(tmp_path, token, THREE))
    assert (cfg.mode, cfg.single) == ("routed", None)
    for e in cfg.providers.values():
        assert (e.speaks, e.breaker_threshold, e.breaker_cooldown_s) == (True, BREAKER_THRESHOLD, BREAKER_COOLDOWN_S) == (True, 3, 10.0)
    assert {n: e.judges for n, e in cfg.providers.items()} == {"citetrail": True, "citemind": False, "citesearch": False}   # only the fixture's citetrail sets it
    assert [r.name for r in cfg.route] == ["guides", "fees", "general"]


def test_the_keys_load_and_reach_the_provider(tmp_path, token):
    text = THREE.replace('timeout_s = 0.5', 'timeout_s = 0.5\njudges = true\nbreaker_threshold = 5\nbreaker_cooldown_s = 2.5')
    r = from_file(put(tmp_path, token, text))
    p = r.providers["citemind"]
    assert p.judges is True and (p.breaker.threshold, p.breaker.cooldown_s) == (5, 2.5)
    assert not r.providers["citesearch"].judges and r.providers["citetrail"].breaker.threshold == 3


def test_the_breaker_uses_its_own_threshold_and_cooldown():
    now = [0.0]
    b = Breaker(lambda: now[0], threshold=2, cooldown_s=4.0)
    b.failure()
    assert b.allow()
    b.failure()
    assert b.blocked() and not b.allow()
    now[0] = 3.9
    assert b.blocked()
    now[0] = 4.1
    assert b.allow() and not b.allow()   # one probe, then closed again until it reports


@pytest.mark.parametrize("old,new,needle", [
    ("timeout_s = 3.0", "timeout_s = 3.0\nbreaker_threshold = 0", "providers.citetrail.breaker_threshold"),
    ("timeout_s = 3.0", "timeout_s = 3.0\nbreaker_cooldown_s = 0", "providers.citetrail.breaker_cooldown_s"),
    ("timeout_s = 3.0", 'timeout_s = 3.0\nspeaks = "maybe"', "providers.citetrail.speaks"),
    ('name = "fees"', 'name = "guides"', "route names must be different"),
    ('name = "fees"', 'name = "has space"', "route.1.name"),
    ('name = "fees"\n', "", "every route needs a name once there is more than one"),
])
def test_refusals(tmp_path, token, old, new, needle):
    assert needle in refusal(tmp_path, token, THREE.replace(old, new, 1))


def test_one_route_needs_no_name(tmp_path, token):
    cfg = load_grounding(put(tmp_path, token, HEAD + '[[route]]\nprimary = "citetrail"\n'))
    assert cfg.route[0].name is None


def test_a_provider_that_may_not_speak_cannot_be_in_a_route(tmp_path, token):
    for who, where in (("citemind", "guides"), ("citetrail", "general")):   # a primary, and (for citetrail in guides) a fallback
        text = THREE.replace(f'[providers.{who}]', f'[providers.{who}]\nspeaks = false')
        msg = refusal(tmp_path, token, text)
        assert "does not speak" in msg and "route" in msg and "bearer-value" not in msg
    only_fallback = THREE.replace('[providers.citetrail]', '[providers.citetrail]\nspeaks = false').replace('[[route]]\nname = "general"\nprimary = "citetrail"', '[[route]]\nname = "general"\nprimary = "citemind"')
    assert "does not speak" in refusal(tmp_path, token, only_fallback)


def test_a_route_with_no_judging_provider_stops_the_start_and_names_the_route(tmp_path, token):
    no_judge = THREE.replace("judges = true\n", "")
    assert "route 1 has no provider with judges = true" in refusal(tmp_path, token, no_judge)   # citemind then citetrail: none judges
    single = 'mode = "single"\nsingle = "citemind"\n' + no_judge
    assert load_grounding(put(tmp_path, token, single)).route[0].primary == "citemind"   # single names its own provider: the route table is not read


def test_a_provider_that_speaks_nowhere_may_be_defined_and_unrouted(tmp_path, token):
    text = THREE.replace('[providers.citesearch]', '[providers.citesearch]\nspeaks = false').replace('primary = "citesearch"', 'primary = "citemind"')
    assert load_grounding(put(tmp_path, token, text)).providers["citesearch"].speaks is False


# ---- single mode ----

def test_single_replaces_the_route_table_with_one_route_and_no_fallback(tmp_path, token):
    cfg = load_grounding(put(tmp_path, token, 'mode = "single"\nsingle = "citemind"\n' + THREE))
    assert cfg.mode == "single" and len(cfg.route) == 1
    (r,) = cfg.route
    assert (r.primary, r.fallback, r.scope, r.tags) == ("citemind", [], None, None)


def test_single_builds_only_that_provider(tmp_path, token):
    r = from_file(put(tmp_path, token, 'mode = "single"\nsingle = "citesearch"\n' + THREE))
    assert list(r.providers) == ["citesearch"] and [x.primary for x in r.routes] == ["citesearch"]


@pytest.mark.parametrize("head,needle", [
    ('mode = "single"\nsingle = "nope"\n', "single names a provider that is not in providers"),
    ('mode = "single"\n', "mode single needs single"),
    ('single = "citetrail"\n', "single is read only when mode is single"),
    ('mode = "ab"\n', "mode"),
])
def test_single_refusals(tmp_path, token, head, needle):
    msg = refusal(tmp_path, token, head + THREE)
    assert needle in msg and "nope" not in msg


def test_single_naming_a_provider_that_does_not_judge_logs_an_error_at_start_and_still_loads(tmp_path, token, caplog):
    with caplog.at_level("ERROR", logger="synapse.knowledge.ground"):
        load_grounding(put(tmp_path, token, 'mode = "single"\nsingle = "citemind"\n' + THREE))
    assert [r.getMessage() for r in caplog.records if r.levelname == "ERROR"] == ["single names a provider that does not judge: measurement only"]
    caplog.clear()
    with caplog.at_level("ERROR", logger="synapse.knowledge.ground"):
        load_grounding(put(tmp_path, token, 'mode = "single"\nsingle = "citetrail"\n' + THREE))   # a judging provider: silent
        load_grounding(put(tmp_path, token, THREE))   # routed mode: silent
    assert not caplog.records


def test_single_names_a_provider_that_speaks(tmp_path, token):
    text = 'mode = "single"\nsingle = "citemind"\n' + THREE.replace('[providers.citemind]', '[providers.citemind]\nspeaks = false').replace('primary = "citemind"', 'primary = "citesearch"')
    assert "single names a provider that does not speak" in refusal(tmp_path, token, text)


# ---- the route budget ----

def test_a_route_whose_timeouts_do_not_fit_the_search_budget_stops_the_start_and_names_the_route(tmp_path, token):
    slow = THREE.replace('timeout_s = 3.0', f'timeout_s = {SEARCH_BUDGET_S - 0.5}')
    msg = refusal(tmp_path, token, slow, build=True)
    assert msg.startswith("grounding.toml: route guides: ") and "search budget" in msg and "timeout_s" in msg and "bearer-value" not in msg


def test_timeouts_that_fit_load_and_a_provider_with_no_timeout_is_not_counted(tmp_path, token):
    assert set(from_file(put(tmp_path, token, THREE)).providers) == {"citetrail", "citemind", "citesearch"}
    no_timeout = THREE.replace('timeout_s = 0.5\n', "")
    assert "citemind" in from_file(put(tmp_path, token, no_timeout)).providers


def test_the_budget_counts_each_providers_grace_and_is_met_exactly_at_the_limit(tmp_path, token):
    from synapse.knowledge.ground.client import GRACE_S
    fit = SEARCH_BUDGET_S - 1.0 - 2 * GRACE_S   # the fees route: citesearch 1.0 s, citetrail, and a grace each
    assert from_file(put(tmp_path, token, THREE.replace('timeout_s = 3.0', f'timeout_s = {fit:.4f}')))
    assert "route fees" in refusal(tmp_path, token, THREE.replace('timeout_s = 3.0', f'timeout_s = {fit + 0.01:.4f}'), build=True)


def test_a_single_route_alone_is_never_over_budget_because_a_long_timeout_is_clamped(tmp_path, token):
    assert from_file(put(tmp_path, token, HEAD.replace("timeout_s = 3.0", "timeout_s = 99") + '[[route]]\nprimary = "citetrail"\n'))


def test_the_answer_gate_builds_no_fallbacks_so_it_has_no_chain_to_budget(tmp_path, token):
    slow = THREE.replace('timeout_s = 3.0', f'timeout_s = {SEARCH_BUDGET_S - 0.5}')
    assert from_file(put(tmp_path, token, slow), fallbacks=False)


# ---- matching: a tag route needs ALL of the ask's tags ----

@pytest.fixture
def table():
    r = gr.GroundRouter({}, [Route(name="a", scope=["cards_help"], primary="x"), Route(name="g", tags=["service", "cards"], primary="x"),
                             Route(name="f", tags=["fees"], primary="x"), Route(name="d", primary="x")])
    return lambda scope, tags: r.route_for(scope, set(tags)).name


@pytest.mark.parametrize("scope,tags,want", [
    ("shared", {"fees"}, "f"),
    ("shared", {"service"}, "g"),
    ("shared", {"service", "cards"}, "g"),
    ("shared", {"cards", "service"}, "g"),
    ("shared", {"fees", "service"}, "d"),            # fees is in route f, service in route g: neither holds both
    ("shared", {"service", "lending"}, "d"),         # an extra tag the route lacks
    ("shared", {"cards"}, "g"),                      # a subset of the route's tags
    ("shared", {"lending"}, "d"),                    # out of type
    ("shared", set(), "d"),                          # untyped: an empty ask is a subset of everything, and must still not match
    ("cards_help", {"lending"}, "a"),                # a scope route has no tags, so its own rule applies
])
def test_the_route_a_question_takes(table, scope, tags, want):
    assert table(scope, tags) == want


def test_a_route_with_scope_and_tags_needs_the_scope_and_all_the_tags():
    r = gr.GroundRouter({}, [Route(name="s", scope=["cards_help"], tags=["cards", "fees"], primary="x"), Route(name="d", primary="x")])
    name = lambda scope, tags: r.route_for(scope, set(tags)).name
    assert name("cards_help", {"cards", "fees"}) == "s" and name("cards_help", {"cards"}) == "s"
    assert name("cards_help", {"cards", "lending"}) == "d" and name("loans_help", {"cards"}) == "d" and name("cards_help", set()) == "d"


def test_a_document_has_every_route_it_shares_a_tag_with_and_always_the_default():
    r = gr.GroundRouter({}, [Route(name="g", tags=["service"], primary="x"), Route(name="f", tags=["fees"], primary="x"),
                             Route(name="s", scope=["cards_help"], primary="x"), Route(name="d", primary="x")])
    names = lambda scope, tags: [x.name for x in r.routes_for_document(scope, tags)]
    assert names("shared", ("fees", "service")) == ["g", "f", "d"]
    assert names("shared", ("fees", "lending")) == ["f", "d"]
    assert names("shared", ()) == ["d"]
    assert names("cards_help", ("lending",)) == ["s", "d"]


# ---- the route name reaches the search log line ----

def test_route_name_is_the_matched_routes_name_or_a_dash():
    named = gr.GroundRouter({}, [Route(name="fees", tags=["fees"], primary="x"), Route(name="general", primary="x")])
    unnamed = gr.GroundRouter({}, [Route(primary="x")])
    ask = lambda tag: gr.Ask("q", "unverified", tag, "shared", RetrievalSettings())
    assert (named.route_name(ask("fees")), named.route_name(ask(None)), named.route_name(ask(("fees", "cards")))) == ("fees", "general", "general")
    assert unnamed.route_name(ask("fees")) == "-"


def test_the_search_log_line_carries_the_route_name(tmp_path, caplog):
    from fastapi.testclient import TestClient
    from test_ground_service import FakeCallState

    from synapse.knowledge.answerlog import AnswerLog
    from synapse.redteam.ground_fakes import FakeProvider, knowledge_app
    f = FakeProvider()
    try:
        app = knowledge_app(tmp_path, f, callstate=FakeCallState(), answer_log=AnswerLog(tmp_path / "answers.db"))
        caplog.set_level("INFO", logger="synapse.knowledge")
        TestClient(app).post("/search", json={"call_id": "u", "query": "what does a SWIFT payment cost", "tier": "verified"}, headers={"Authorization": "Bearer tok-u"})
        assert "served=p0 provider_error=- route=-" in caplog.text
        assert TestClient(app).get("/healthz").json()["mode"] == "routed"
    finally:
        f.close()


# ---- the shipped files and the three-type example ----

@pytest.mark.parametrize("f", [DEFAULT_FILE, HOST_FILE])
def test_the_three_type_example_is_a_commented_block_that_loads_from_a_temp_copy(f, tmp_path):
    text = f.read_text()
    block = re.search(r"^# --- three-type example\n.*?^# --- end example\n", text, re.MULTILINE | re.DOTALL).group(0)
    routes = "".join(ln[2:] + "\n" for ln in block.splitlines()[1:-1])   # every line of the block is "# " plus TOML (a comment inside is "# # ...")
    citesearch = re.search(r"^# \[providers\.citesearch\]\n(?:# .*\n)+", text, re.MULTILINE).group(0)
    on = text.replace(block, "").replace(citesearch, "".join(ln[2:] + "\n" for ln in citesearch.splitlines()))
    on = on.replace('[[route]]\nprimary = "citetrail"\n', "")
    copy = tmp_path / "grounding.toml"
    copy.write_text(on + "\n" + routes)
    cfg = load_grounding(copy)
    assert [(r.name, r.primary, r.fallback, r.tags) for r in cfg.route] == [
        ("guides", "citemind", ["citetrail"], ["service"]), ("fees", "citesearch", ["citetrail"], ["fees"]), ("general", "citetrail", [], None)]
    assert cfg.providers["citesearch"].speaks and not cfg.providers["citesearch"].write_secret_file   # read only here: no ingest until it serves v0.3
    with pytest.raises(ConfigError, match="grounding.toml: route guides"):   # the shipped citemind 2.0 s does not fit behind citetrail 5.0 s
        check_route_budgets(cfg.route, cfg.providers, SEARCH_BUDGET_S, "grounding.toml")
    for name, seconds in (("citemind", "0.5"), ("citesearch", "1.0")):   # the block's own instruction
        copy.write_text(re.sub(rf"(\[providers\.{name}\](?:(?!\n\[).)*?\ntimeout_s = )2\.0", rf"\g<1>{seconds}", copy.read_text(), flags=re.DOTALL))
    cfg = load_grounding(copy)
    check_route_budgets(cfg.route, cfg.providers, SEARCH_BUDGET_S, "grounding.toml")
    assert (cfg.providers["citemind"].timeout_s, cfg.providers["citesearch"].timeout_s) == (0.5, 1.0)


def test_the_shipped_files_keep_todays_behaviour():
    for f in (DEFAULT_FILE, DEFAULT_FILE.with_name("grounding.host.toml")):
        cfg = load_grounding(f)
        assert (cfg.mode, [(r.primary, r.fallback, r.tags) for r in cfg.route]) == ("routed", [("citetrail", [], None)])
        assert list(cfg.providers) == ["citetrail", "citemind"] and all(p.speaks for p in cfg.providers.values())


def test_the_search_reply_and_span_carry_the_route_and_healthz_the_mode(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, call

    from fastapi.testclient import TestClient
    from test_ground_service import FakeCallState

    from synapse.knowledge import app as knowledge_app_module
    from synapse.knowledge.answerlog import AnswerLog
    from synapse.knowledge.app import create_app
    from synapse.redteam.ground_fakes import FakeProvider, count_words, grounding

    span = MagicMock()
    monkeypatch.setattr(knowledge_app_module, "trace", SimpleNamespace(get_current_span=lambda: span))   # only this module's span: the clients keep the real one
    f = FakeProvider()
    try:
        router = from_file(grounding(tmp_path, f))
        router.routes[0] = router.routes[0].model_copy(update={"name": "general"})
        c = TestClient(create_app(router, count_words, callstate=FakeCallState(), answer_log=AnswerLog(tmp_path / "answers.db")))
        r = c.post("/search", json={"call_id": "u", "query": "what does a SWIFT payment cost", "tier": "verified"}, headers={"Authorization": "Bearer tok-u"})
        assert r.json()["route"] == "general" and call("synapse.knowledge.route", "general") in span.set_attribute.call_args_list
        assert c.get("/healthz").json()["mode"] == "routed"
    finally:
        f.close()
