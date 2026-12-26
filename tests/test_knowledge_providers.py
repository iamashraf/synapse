"""GET /documents/_providers: each configured grounding entry with its ground path, required flags checked against its live capabilities,
store and health; and the OKF v2 ingest format, offered only by live capabilities. Default config: nothing new."""
import asyncio
import base64
import json

import httpx
import pytest
from knowledge_fakes import write

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import DEFAULT_FILE, load_grounding
from synapse.redteam.ground_fakes import CAPS, count_words
from synapse.tls.asgi import PolicyMiddleware
from synapse.tls.policies import KNOWLEDGE

TOKEN, READ = "w" * 48, "r" * 48
GOOD = "# Wire fees\n\nAn outbound wire costs forty two pounds exactly.\n"
OKF_CAPS = CAPS | {"supports": {"okf_nav": True, "ingest": True}}


class Caps:
    """One provider URL: /v1/capabilities answers `caps`, or fails while `down`."""

    def __init__(self, caps=CAPS):
        self.caps, self.down = caps, False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json=self.caps) if request.url.path == "/v1/capabilities" else httpx.Response(404, json={})


def entry(name: str, up: Caps, **kw) -> gr.RemoteProvider:
    path = kw.pop("ground_path", "/v1/ground")
    client = GroundClient("https://user:pw@relay.internal:8720", "secret-token", transport=httpx.MockTransport(up), ground_path=path)
    return gr.RemoteProvider(name, client, judges=True, **kw)


def router(*providers: gr.RemoteProvider) -> gr.GroundRouter:
    return gr.GroundRouter({p.name: p for p in providers}, [gr.Route(primary=providers[0].name)])


def snap(r: gr.GroundRouter) -> dict:
    return asyncio.run(r.snapshot())


def row(out: dict, name: str) -> dict:
    return next(p for p in out["providers"] if p["name"] == name)


# ---- the snapshot ----

def test_an_entry_whose_provider_advertises_okf_nav_offers_okf_v2():
    out = snap(router(entry("citetrail", Caps(OKF_CAPS)), entry("citetrail-okf", Caps(OKF_CAPS), ground_path="/v2/ground", requires=("okf_nav",), store="citetrail")))
    okf = row(out, "citetrail-okf")
    assert okf == {"name": "citetrail-okf", "ground_path": "/v2/ground", "store": "citetrail", "requires": [{"flag": "okf_nav", "state": "met"}],
                   "health": "ok", "breaker": "closed"}
    assert row(out, "citetrail")["requires"] == [] and row(out, "citetrail")["store"] == "citetrail"
    assert out["ingest_formats"] == ["okf_v2"]


def test_a_provider_that_does_not_advertise_okf_nav_leaves_the_flag_unmet_and_the_option_hidden():
    out = snap(router(entry("okf", Caps(CAPS | {"supports": {"okf_nav": False}}), requires=("okf_nav",))))
    assert row(out, "okf")["requires"] == [{"flag": "okf_nav", "state": "unmet"}]
    assert row(out, "okf")["health"] == "unusable"   # loaded, but a required flag is false: it answers unsupported_flag
    assert out["ingest_formats"] == []


def test_an_unreachable_provider_reads_unknown_never_met():
    up = Caps(OKF_CAPS)
    up.down = True
    out = snap(router(entry("okf", up, requires=("okf_nav",))))
    assert row(out, "okf")["requires"] == [{"flag": "okf_nav", "state": "unknown"}]
    assert row(out, "okf")["health"] == "unreachable"
    assert out["ingest_formats"] == []


def test_capabilities_that_loaded_once_and_then_failed_are_stale_so_unknown():
    up, clock = Caps(OKF_CAPS), [0.0]
    p = entry("okf", up, requires=("okf_nav",))
    p.clock = lambda: clock[0]
    r = router(p)
    assert snap(r)["ingest_formats"] == ["okf_v2"]
    up.down, clock[0] = True, 60.0   # past the refresh interval: the snapshot asks again, and fails
    out = snap(r)
    assert p.caps is not None   # the search path keeps its old capabilities, as before
    assert row(out, "okf")["requires"] == [{"flag": "okf_nav", "state": "unknown"}] and row(out, "okf")["health"] == "unreachable"
    assert out["ingest_formats"] == [] and not asyncio.run(r.offers("okf_v2"))


def test_okf_nav_on_an_entry_that_does_not_require_it_offers_nothing():
    """The option follows an entry configured for it (requires okf_nav), whatever its name: a plain entry on an OKF-capable provider shows nothing new."""
    out = snap(router(entry("anything", Caps(OKF_CAPS))))
    assert out["ingest_formats"] == [] and row(out, "anything")["requires"] == []


def test_no_url_token_or_credential_leaves_in_the_snapshot():
    text = json.dumps(snap(router(entry("okf", Caps(OKF_CAPS), requires=("okf_nav",)))))
    for secret in ("secret-token", "user", "pw", "relay.internal", "8720", "https", "peer"):
        assert secret not in text


@pytest.mark.parametrize("supports", [{"okf_nav": "true"}, {"okf_nav": 1}, ["okf_nav"], "okf_nav", None])
def test_okf_nav_counts_only_as_the_boolean_true_in_a_supports_object(supports):
    out = snap(router(entry("okf", Caps(CAPS | {"supports": supports}), requires=("okf_nav",))))
    assert row(out, "okf")["requires"] == [{"flag": "okf_nav", "state": "unmet"}] and row(out, "okf")["health"] == "unusable"
    assert out["ingest_formats"] == []


class Counting(Caps):
    def __init__(self, caps=OKF_CAPS, delay=0.0):
        super().__init__(caps)
        self.fetches, self.delay = 0, delay

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.fetches += 1
        await asyncio.sleep(self.delay)
        return self(request)


def counted(up: Counting, clock: list[float], **kw) -> gr.RemoteProvider:
    client = GroundClient("http://upstream", "secret-token", transport=httpx.MockTransport(up.handle))
    p = gr.RemoteProvider("okf", client, judges=True, requires=("okf_nav",), clock=lambda: clock[0], **kw)
    return p


def test_repeated_snapshots_while_caps_are_unknown_fetch_once_per_retry_interval():
    up, clock = Counting(delay=0.05), [0.0]
    up.down = True
    r = router(counted(up, clock))

    async def many():
        await asyncio.gather(*(r.snapshot() for _ in range(20)))
    asyncio.run(many())
    assert up.fetches == 1   # one flight for 20 callers
    clock[0] = 5.0
    snap(r)
    assert up.fetches == 1   # caps unknown: never sooner than CAPS_RETRY_S, the search path's own pace
    up.down, clock[0] = False, 10.0
    assert snap(r)["ingest_formats"] == ["okf_v2"] and up.fetches == 2


def test_a_snapshot_whose_caller_leaves_still_loads_the_capabilities():
    up, clock = Counting(delay=0.2), [0.0]
    p = counted(up, clock)
    r = router(p)

    async def leave():
        t = asyncio.ensure_future(r.snapshot())
        await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await p._refresh   # shielded: the fetch runs to its end
    asyncio.run(leave())
    assert p.caps is not None and p.caps_ok and up.fetches == 1


def test_offers_never_trusts_a_success_older_than_the_refresh_interval():
    up, clock = Counting(), [0.0]
    p = counted(up, clock)
    r = router(p)
    assert asyncio.run(r.offers("okf_v2"))
    clock[0] = 60.0
    up.down = True
    assert not asyncio.run(r.offers("okf_v2"))   # refetched inside the check, and failed


def test_offers_refuses_a_stale_success_even_when_no_refresh_ran(monkeypatch):
    up, clock = Counting(), [0.0]
    p = counted(up, clock)
    r = router(p)
    assert asyncio.run(r.offers("okf_v2"))

    async def no_refresh(*a, **kw):
        return None
    monkeypatch.setattr(p, "refresh_due", no_refresh)
    clock[0] = 60.0
    assert p.caps_ok and not asyncio.run(r.offers("okf_v2"))


# ---- the route ----

class State:
    def get_state(self, call_id, token, caller_sid=""):
        return {"state": "verified"}


class Peer:
    def __init__(self, app, peer):
        self.app, self.peer = app, peer

    async def __call__(self, scope, receive, send):
        scope.setdefault("state", {})["peer"] = self.peer
        await self.app(scope, receive, send)


def app_for(tmp_path, ground: gr.GroundRouter):
    bank = tmp_path / "bank"
    bank.mkdir()
    write(bank, "bank-doc", "public", "# Bank doc\nThe monthly fee is five pounds.")
    store = DocStore(bank, tmp_path / "data" / "drafts", tmp_path / "data" / "approved", tmp_path / "data" / "withdrawn")
    app = create_app(ground, count_words, callstate=State(), read_token=READ, write_token=TOKEN, docstore=store, answer_log=AnswerLog(tmp_path / "a.db"))
    guarded = PolicyMiddleware(app, KNOWLEDGE)

    def call(method, path, peer="console", bearer=TOKEN, json_body=None):
        headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}

        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=Peer(guarded, peer)), base_url="http://k") as c:
                return await c.request(method, path, headers=headers, json=json_body)
        return asyncio.run(go())
    return call


def test_the_route_answers_the_console_with_the_documents_bearer_only(tmp_path):
    call = app_for(tmp_path, router(entry("okf", Caps(OKF_CAPS), requires=("okf_nav",))))
    ok = call("GET", "/documents/_providers")
    assert ok.status_code == 200 and ok.json()["ingest_formats"] == ["okf_v2"]
    assert call("GET", "/documents/_providers", bearer=None).status_code == 403
    assert call("GET", "/documents/_providers", bearer=READ).status_code == 403   # the read bearer does not open a documents route
    assert call("GET", "/documents/_providers", peer="agent-worker").status_code == 403


def upload(call, fmt=None):
    body = {"filename": "wire-fees.md", "content_b64": base64.b64encode(GOOD.encode()).decode(), "audience": "verified"} | ({"format": fmt} if fmt else {})
    return call("POST", "/documents", json_body=body)


def test_an_okf_v2_upload_is_refused_unless_a_live_entry_offers_it(tmp_path):
    up = Caps(OKF_CAPS)
    up.down = True
    call = app_for(tmp_path, router(entry("okf", up, requires=("okf_nav",))))
    refused = upload(call, "okf_v2")
    assert (refused.status_code, refused.json()) == (422, {"detail": "okf unavailable"})
    assert upload(call, "markdown").status_code == 422   # a closed set
    assert upload(call).status_code == 200   # no format: as before


def test_an_okf_v2_upload_is_taken_when_a_live_entry_offers_it(tmp_path):
    call = app_for(tmp_path, router(entry("okf", Caps(OKF_CAPS), requires=("okf_nav",))))
    assert call("GET", "/documents/_providers").json()["ingest_formats"] == ["okf_v2"]
    assert upload(call, "okf_v2").status_code == 200


# ---- the shipped config: nothing new ----

def shipped_router() -> gr.GroundRouter:
    """The shipped grounding file's routed entries, every one on a provider that DOES advertise okf_nav: still nothing is offered."""
    cfg = load_grounding(DEFAULT_FILE)
    used = {n for r in cfg.route for n in (r.primary, *r.fallback)}
    providers = {n: entry(n, Caps(OKF_CAPS), ground_path=e.ground_path, requires=tuple(e.requires), store=e.store) for n, e in cfg.providers.items() if n in used}
    return gr.GroundRouter(providers, cfg.route)


def test_the_shipped_config_offers_no_okf_option_even_on_an_okf_capable_provider():
    out = snap(shipped_router())
    assert out == {"providers": [{"name": "citetrail", "ground_path": "/v1/ground", "store": "citetrail", "requires": [], "health": "ok", "breaker": "closed"}],
                   "ingest_formats": []}


def test_the_shipped_config_keeps_every_existing_payload_byte_identical(tmp_path):
    """Golden, taken on main 115d3e1eb before this change: /healthz and /documents read the same bytes."""
    call = app_for(tmp_path, shipped_router())
    assert call("GET", "/healthz", bearer=None).content == b'{"status":"ok","providers":{"citetrail":false},"mode":"routed"}'
    docs = call("GET", "/documents")
    assert docs.status_code == 200
    assert docs.content == (b'{"documents":[{"id":"bank-doc","title":"Bank doc","audience":"public","effective_date":"2026-01-01","tags":[],"chars":42,'
                            b'"sha256":"493f59cf17f116bd78c9b122e900e1a219d3ab86da1a2aa0662bc2556c2d091b","status":"approved","builtin":true,'
                            b'"sync":{"state":"none","providers":[]}}],"reconciler":{}}')
