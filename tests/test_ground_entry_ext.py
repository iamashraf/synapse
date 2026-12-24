"""Provider entry extensions: ground_path, requires and store. Defaults keep today's behaviour; two entries on one store write it once."""
import asyncio
import json
import random

import httpx
import pytest
from ingest_fakes import READ, WRITE, IngestFake
from ingest_harness import FM
from pydantic import ValidationError

from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import DEFAULT_FILE, GroundingConfig, GroundProvider, Route, check_route_budgets, load_grounding
from synapse.knowledge.ground.ingest_client import IngestClient
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.settings import RetrievalSettings
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.outbox import Outbox
from synapse.knowledge.sync.send import Sender
from synapse.redteam.ground_fakes import CAPS, body

ASK = gr.Ask("what is the limit", "unverified", None, "shared", RetrievalSettings())
EXAMPLE = DEFAULT_FILE.with_name("grounding.okf.example.toml")


class Upstream:
    """One provider URL: answers capabilities and ground on any path in `ground`, 404 elsewhere; records every request path."""

    def __init__(self, caps=None, ground=("/v1/ground", "/v2/ground")):
        self.caps, self.ground, self.paths = caps or CAPS, set(ground), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.paths.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/v1/capabilities":
            return httpx.Response(200, json=self.caps)
        if request.method == "POST" and request.url.path in self.ground:
            return httpx.Response(200, json=body())
        return httpx.Response(404, json={"error": "not_found"})

    def posts(self) -> list[str]:
        return [p for m, p in self.paths if m == "POST"]


def provider(up: Upstream, name: str, **kw) -> gr.RemoteProvider:
    path = kw.pop("ground_path", None)
    client = GroundClient("http://upstream", "secret-token", transport=httpx.MockTransport(up), **({"ground_path": path} if path else {}))
    return gr.RemoteProvider(name, client, judges=True, **kw)


def run(coro):
    return asyncio.run(coro)


# ---- config ----

def test_the_new_fields_default_to_todays_behaviour():
    e = GroundProvider(url="http://h:1", secret_file="t")
    assert (e.ground_path, e.requires, e.store) == ("/v1/ground", [], None)


def _cfg(**entry) -> dict:
    return {"providers": {"own": {"url": "http://h:1", "secret_file": "t", "judges": True}, "okf": {"url": "http://h:1", "secret_file": "t", "judges": True, **entry}},
            "route": [{"primary": "okf"}]}


@pytest.mark.parametrize("path", ["v2/ground", "/v2/../ground", "/v2/./ground", "//evil.example/v2/ground", "https://evil.example/v2/ground", "/v2/ground?x=1",
                                  "/v2/ground#x", "/v2/%2e%2e/ground", "/v2/ground/", "/", "", "/v2//ground", "/v2\\ground"])
def test_a_bad_ground_path_is_refused_at_load(path):
    with pytest.raises(ValidationError, match="ground_path is an absolute path"):
        GroundingConfig.model_validate(_cfg(ground_path=path))


def test_a_good_ground_path_and_requires_load():
    cfg = GroundingConfig.model_validate(_cfg(ground_path="/v2/ground", requires=["okf_nav"], store="own"))
    assert (cfg.providers["okf"].ground_path, cfg.providers["okf"].requires, cfg.providers["okf"].store) == ("/v2/ground", ["okf_nav"], "own")


@pytest.mark.parametrize("flag", ["", "Bad-Flag", "x" * 41, "a.b"])
def test_a_bad_required_flag_name_is_refused(flag):
    with pytest.raises(ValidationError):
        GroundingConfig.model_validate(_cfg(requires=[flag]))


@pytest.mark.parametrize("entry, why", [({"store": "missing"}, "store"), ({"store": "okf"}, None)])
def test_store_must_name_an_entry(entry, why):
    if why:
        with pytest.raises(ValidationError, match="store"):
            GroundingConfig.model_validate(_cfg(**entry))
    else:
        assert GroundingConfig.model_validate(_cfg(**entry)).providers["okf"].store == "okf"


def test_a_store_owner_must_own_its_store():
    cfg = _cfg(store="own")
    cfg["providers"]["own"]["store"] = "okf"
    with pytest.raises(ValidationError, match="store"):
        GroundingConfig.model_validate(cfg)


@pytest.mark.parametrize("field", ["write_secret_file", "purge_secret_file", "write_tls_dir"])
def test_an_entry_on_another_entrys_store_has_no_write_fields(field):
    with pytest.raises(ValidationError, match="store"):
        GroundingConfig.model_validate(_cfg(store="own", **{"write_secret_file": "w", field: "x"}))


def test_a_provider_on_another_store_refuses_a_write_client():
    with pytest.raises(ValueError, match="store"):
        gr.RemoteProvider("okf", GroundClient("http://h:1", "t"), ingest=IngestClient("http://h:1", WRITE, timeout_s=1.0), store="own")


def test_the_example_entry_parses_and_fits_the_budget():
    cfg = load_grounding(EXAMPLE)
    okf = cfg.providers["citetrail-okf"]
    assert (okf.ground_path, okf.requires, okf.store) == ("/v2/ground", ["okf_nav"], "citetrail")
    assert okf.url == cfg.providers["citetrail"].url and okf.write_secret_file is None
    check_route_budgets(cfg.route, cfg.providers, gr.SEARCH_BUDGET_S, EXAMPLE.name)


def test_from_file_builds_the_store_owner_even_when_no_route_names_it(tmp_path):
    token = tmp_path / "tok"
    token.write_text("secret-token")
    token.chmod(0o600)
    path = tmp_path / "g.toml"
    path.write_text(f'[providers.own]\nurl = "http://127.0.0.1:9"\nsecret_file = "{token}"\njudges = true\n\n'
                    f'[providers.okf]\nurl = "http://127.0.0.1:9"\nsecret_file = "{token}"\njudges = true\nground_path = "/v2/ground"\nrequires = ["okf_nav"]\nstore = "own"\n\n'
                    '[[route]]\nprimary = "okf"\n')
    r = gr.from_file(path, env={})
    assert set(r.providers) == {"own", "okf"} and r.providers["okf"].store == "own" and r.providers["own"].store == "own"
    assert r.providers["okf"].client.ground_path == "/v2/ground" and r.providers["own"].client.ground_path == "/v1/ground"
    assert r.providers["okf"].requires == ("okf_nav",)
    run(r.aclose())


# ---- ground_path and requires ----

def test_the_ground_request_goes_to_ground_path_and_capabilities_stay_on_v1():
    up = Upstream()
    run(provider(up, "okf", ground_path="/v2/ground").search(ASK, 2.0))
    assert up.posts() == ["/v2/ground"] and ("GET", "/v1/capabilities") in up.paths


def test_the_default_ground_path_is_v1():
    up = Upstream()
    run(provider(up, "own").search(ASK, 2.0))
    assert up.posts() == ["/v1/ground"]


@pytest.mark.parametrize("supports", [{}, {"okf_nav": False}, {"okf_nav": "true"}, None])
def test_a_missing_required_flag_answers_unsupported_and_sends_nothing(supports):
    caps = {**CAPS, **({"supports": supports} if supports is not None else {})}
    up = Upstream(caps)
    p = provider(up, "okf", ground_path="/v2/ground", requires=("okf_nav",))
    with pytest.raises(Unavailable) as e:
        run(p.search(ASK, 2.0))
    assert e.value.reason == "unsupported_flag" and up.posts() == [] and not p.usable() and p.breaker.state() == "closed"


def test_a_present_required_flag_is_used():
    up = Upstream({**CAPS, "supports": {"okf_nav": True}})
    p = provider(up, "okf", ground_path="/v2/ground", requires=("okf_nav",))
    result, _ = run(p.search(ASK, 2.0))
    assert result.status == "ok" and up.posts() == ["/v2/ground"] and p.usable()


# ---- 404 and fallback ----

def _pair(up):
    return {"okf": provider(up, "okf", ground_path="/v2/ground"), "own": provider(up, "own")}


def test_a_404_on_ground_path_falls_back_only_to_an_explicit_fallback():
    up = Upstream(ground=("/v1/ground",))
    served = run(gr.GroundRouter(_pair(up), [Route(primary="okf", fallback=["own"])]).search(ASK, 5.0))
    assert (served.provider, served.why, served.primary_error) == ("own", "fallback:config_http_404", "config_http_404")
    assert up.posts() == ["/v2/ground", "/v1/ground"]


def test_a_404_on_ground_path_with_no_fallback_is_unavailable_and_never_retried_on_v1():
    up = Upstream(ground=("/v1/ground",))
    with pytest.raises(Unavailable) as e:
        run(gr.GroundRouter(_pair(up), [Route(primary="okf")]).search(ASK, 5.0))
    assert e.value.reason == "config_http_404" and up.posts() == ["/v2/ground"]


def test_a_missing_required_flag_falls_back_by_its_code():
    up = Upstream()
    ps = {"okf": provider(up, "okf", ground_path="/v2/ground", requires=("okf_nav",)), "own": provider(up, "own")}
    served = run(gr.GroundRouter(ps, [Route(primary="okf", fallback=["own"])]).search(ASK, 5.0))
    assert (served.provider, served.why) == ("own", "fallback:unsupported_flag") and up.posts() == ["/v1/ground"]


# ---- cache ----

def test_cache_keys_differ_per_entry_on_one_url():
    up = Upstream()
    ps = _pair(up)
    r = gr.GroundRouter(ps, [Route(name="a", scope=["alpha"], primary="okf"), Route(name="b", primary="own")])
    for p in ps.values():
        run(p.refresh_caps())
        p.index_version = "v1"
    assert r._key(ps["okf"], ASK) != r._key(ps["own"], ASK)
    run(r.search(gr.Ask(ASK.query, ASK.tier, None, "alpha", ASK.cfg), 5.0))
    second = run(r.search(ASK, 5.0))   # same question on the other entry: asked, not served from the first entry's cache
    assert second.by == "own" and up.posts() == ["/v2/ground", "/v1/ground"]


# ---- sync: two entries, one store ----

class Shared:
    """p0 owns store A, p1 is a second entry on A (store = p0, no write client), p2 owns store B and the default route."""

    def __init__(self, tmp_path, routes):
        self.now = [1000.0]
        self.a, self.b = IngestFake(), IngestFake()
        self.store = DocStore(tmp_path / "bank", tmp_path / "drafts", tmp_path / "approved", tmp_path / "withdrawn")
        for d in (self.store.bank, self.store.drafts, self.store.approved, self.store.withdrawn):
            d.mkdir(exist_ok=True)
        own = lambda name, f: gr.RemoteProvider(name, GroundClient(f.url, READ), judges=True, ingest=IngestClient(f.url, WRITE, timeout_s=1.0))   # noqa: E731
        self.providers = {"p0": own("p0", self.a), "p1": gr.RemoteProvider("p1", GroundClient(self.a.url, READ), judges=True, store="p0"), "p2": own("p2", self.b)}
        self.router = gr.GroundRouter(self.providers, routes)
        self.outbox = Outbox(tmp_path / "data" / "sync.db", clock=lambda: self.now[0])
        self.engine = SyncEngine(self.store, self.router, self.outbox, clock=lambda: self.now[0],
                                 sender=Sender(self.outbox, lambda: self.now[0], random.Random(1)))   # noqa: S311 - jitter in a test, not a secret
        for p in self.providers.values():
            run(p.refresh_caps())

    def approve(self, id, scope):
        (self.store.approved / f"{id}.md").write_text(FM.format(aud="public", extra=f"scope: {scope}\n", title="Limits", body="The limit is ten."), encoding="utf-8")
        with self.store.lock:
            self.engine.note([id])
        self.engine.attempt([id])

    def tick(self):
        for p in self.providers.values():
            self.engine.tick_provider(p)

    def puts(self, fake, id):
        return sum(1 for m, path, _, _ in fake.log if m == "PUT" and path == f"/v1/documents/{id}")

    def close(self):
        self.engine.close()
        self.outbox.close()
        for p in self.providers.values():
            p.ingest and p.ingest.close()
        self.a.close()
        self.b.close()


@pytest.fixture
def shared(tmp_path, request):
    s = Shared(tmp_path, request.param)
    yield s
    s.close()


BOTH = [Route(name="both", scope=["alpha"], primary="p1", fallback=["p0"]), Route(name="d", primary="p2")]
SPLIT = [Route(name="okf", scope=["alpha"], primary="p1"), Route(name="own", scope=["beta"], primary="p0"), Route(name="d", primary="p2")]


@pytest.mark.parametrize("shared", [BOTH], indirect=True)
def test_a_document_routed_to_two_entries_on_one_store_is_written_once(shared):
    shared.approve("doc-a", "alpha")
    shared.tick()
    assert shared.puts(shared.a, "doc-a") == 1 and "doc-a" in shared.a.docs and "doc-a" in shared.b.docs
    assert [p.name for p in shared.engine.chain(shared.engine.snapshot()["doc-a"])] == ["p0", "p2"]
    st = shared.engine.status()["doc-a"]
    assert st.state == "synced" and [x.provider for x in st.providers] == ["p0", "p2"]


@pytest.mark.parametrize("shared", [SPLIT], indirect=True)
def test_a_document_routed_only_to_the_second_entry_lands_in_the_shared_store_and_a_pass_of_the_owner_keeps_it(shared):
    shared.approve("doc-a", "alpha")   # only route okf (p1) and the default (p2) take it
    shared.approve("doc-b", "beta")
    for _ in range(2):
        shared.tick()
    assert {"doc-a", "doc-b"} <= set(shared.a.docs) and not shared.a.tombstones
    assert not any(m == "DELETE" for m, *_ in shared.a.log)   # the owner's pass never unroutes what the other entry serves
    assert shared.puts(shared.a, "doc-a") == 1


@pytest.mark.parametrize("shared", [SPLIT], indirect=True)
def test_evidence_from_the_second_entry_counts_as_routed_to_its_store(shared):
    doc = type("D", (), {"scope": "alpha", "tags": ()})()
    assert shared.router._writers(doc) == {"p0", "p2"}
