"""/api/demo/simulator: demo callers' ids from call-state, only with SYNAPSE_DEMO_SEED=1, no session, ids only."""
import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState

UPSTREAM = {"callers": [{"name": "Marta Lindqvist", "customer_id": "C1001", "card_last4": "4242", "pin": "7391"},
                        {"name": "Daniel Osei", "customer_id": "C1002", "card_last4": "1881", "card": "4111111111111111"},
                        {"name": "Bad", "customer_id": "x y", "card_last4": "12"},
                        {"name": "<script>", "customer_id": "C1003", "card_last4": "0000"}, {"customer_id": "C1004", "card_last4": "0001"}]}


@pytest.fixture
def sim(tmp_path, monkeypatch):
    seen, state = [], {"answer": lambda: httpx.Response(200, json=UPSTREAM)}

    def handler(req):
        seen.append((req.url.path, dict(req.headers)))
        return state["answer"]()

    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(handler))
    env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    monkeypatch.setenv("CONSOLE_INSECURE_LOOPBACK_COOKIES", "1")
    env.seen, env.state = seen, state
    env.anon = TestClient(env.app, base_url=ORIGIN, raise_server_exceptions=False)
    return env


def test_on_returns_ids_only_with_the_service_credential_and_no_session(sim):
    r = sim.anon.get("/api/demo/simulator")
    assert r.status_code == 200
    assert r.json() == {"callers": [{"name": "Marta Lindqvist", "customer_id": "C1001", "card_last4": "4242"},
                                {"name": "Daniel Osei", "customer_id": "C1002", "card_last4": "1881"}]}
    assert "7391" not in r.text and "4111" not in r.text
    (path, h), = sim.seen
    assert path == "/demo/simulator" and h["x-staff-token"] == SECRET


@pytest.mark.parametrize("value", [None, "0", "true", "", " 1", "01", "1\n", "TRUE", "yes"])
def test_off_is_404_and_call_state_is_not_asked(sim, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SYNAPSE_DEMO_SEED")
    else:
        monkeypatch.setenv("SYNAPSE_DEMO_SEED", value)
    r = sim.anon.get("/api/demo/simulator")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found" and sim.seen == []


def test_call_state_down_or_odd_shape_is_503(sim):
    sim.state["answer"] = lambda: httpx.Response(500)
    assert sim.anon.get("/api/demo/simulator").status_code == 503
    sim.state["answer"] = lambda: httpx.Response(200, json={"callers": "x"})
    assert sim.anon.get("/api/demo/simulator").status_code == 503


def test_no_call_state_configured_is_404(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    monkeypatch.setenv("CONSOLE_INSECURE_LOOPBACK_COOKIES", "1")
    env = Env(tmp_path)
    assert TestClient(env.app, base_url=ORIGIN).get("/api/demo/simulator").status_code == 404


@pytest.mark.parametrize("var,value", [("SYNAPSE_REQUIRE_TLS", "1"), ("SYNAPSE_ENV", "prod"), ("CONSOLE_INSECURE_LOOPBACK_COOKIES", None)])
def test_posture_failures_are_404_and_call_state_is_not_asked(sim, monkeypatch, var, value):
    monkeypatch.delenv(var, raising=False) if value is None else monkeypatch.setenv(var, value)
    r = sim.anon.get("/api/demo/simulator")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found" and sim.seen == []


def _rows(sim, rows):
    sim.state["answer"] = lambda: httpx.Response(200, json={"callers": rows})
    return sim.anon.get("/api/demo/simulator").json()["callers"]


GOOD = {"name": "Ann", "customer_id": "C1", "card_last4": "1234"}


@pytest.mark.parametrize("field,bad", [("name", "A" * 65), ("name", "Ann<b>"), ("card_last4", "12345"),
                                       *[(f, v) for f in GOOD for v in (None, True, 5)]])
def test_a_row_with_one_bad_field_is_dropped(sim, field, bad):
    assert _rows(sim, [{**GOOD, field: bad}, {**GOOD, "customer_id": "C2"}]) == [{**GOOD, "customer_id": "C2"}]


def test_capped_at_50_and_deduped_on_customer_id_first_wins(sim):
    rows = [{**GOOD, "name": "First"}, {**GOOD, "name": "Second"}] + [{**GOOD, "customer_id": f"D{i}"} for i in range(80)]
    out = _rows(sim, rows)
    assert len(out) == 50 and out[0]["name"] == "First" and len({c["customer_id"] for c in out}) == 50


def test_rate_limit_is_429_in_the_usual_shape_and_normal_use_is_not_hit(sim):
    for _ in range(30):
        assert sim.anon.get("/api/demo/simulator").status_code == 200
    r = sim.anon.get("/api/demo/simulator")
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited" and r.headers["retry-after"] == "60"
    assert len(sim.seen) == 30
