"""GET /demo/simulator: the demo's caller fixtures. Only with SYNAPSE_DEMO_SEED=1, and then like the staff routes:
the console identity (the guard) plus the staff token (the route)."""
import os

import pytest
from fastapi.testclient import TestClient

from synapse.policy.engine import authorize
from synapse.policy.model import Resource, Subject
from tests.policy_cases import ctx
from tests.test_callstate_store import ORIGIN, make_app

STAFF = "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"
BODY = {"callers": [{"name": "Marta Lindqvist", "customer_id": "C1001", "card_last4": "1111"},
                    {"name": "Daniel Osei", "customer_id": "C1002", "card_last4": "3333"}]}


def get(tmp_path, monkeypatch, flag, sent=STAFF):
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    if flag is None:
        monkeypatch.delenv("SYNAPSE_DEMO_SEED", raising=False)
    else:
        monkeypatch.setenv("SYNAPSE_DEMO_SEED", flag)
    c = TestClient(make_app(tmp_path), base_url=ORIGIN)
    return c.get("/demo/simulator", headers={} if sent is None else {"X-Staff-Token": sent})


@pytest.mark.parametrize("flag", [None, "", "0", "true"])
def test_flag_off_is_a_plain_404_with_no_ids(tmp_path, monkeypatch, flag):
    r = get(tmp_path, monkeypatch, flag)
    assert r.status_code == 404 and "C100" not in r.text


def test_flag_on_with_the_staff_token_gets_the_exact_body(tmp_path, monkeypatch):
    r = get(tmp_path, monkeypatch, "1")
    assert r.status_code == 200 and r.json() == BODY
    assert not any(s in r.text for s in ("4821", "7305", "1988", "1991"))


@pytest.mark.parametrize("sent", [None, "", "wrong", STAFF[:-1]])
def test_flag_on_without_the_staff_token_is_403_like_the_staff_routes(tmp_path, monkeypatch, sent):
    r = get(tmp_path, monkeypatch, "1", sent=sent)
    assert (r.status_code, r.json()) == (403, {"detail": "forbidden"})


@pytest.mark.parametrize("who", ["agent", "ops", "memory", "e2e", "browser", None])
def test_only_the_console_identity_passes_the_guard(who):
    d = authorize(Subject(who, "internal"), "staff.demo_simulator", Resource("page"), ctx())
    assert not d.allow and d.rule_id == "P29"
    assert authorize(Subject("console", "internal"), "staff.demo_simulator", Resource("page"), ctx()).allow
    assert not authorize(Subject("console", "public"), "staff.demo_simulator", Resource("page"), ctx()).allow


def test_the_route_and_its_policy_row_exist_only_with_the_flag(tmp_path, monkeypatch):
    from synapse.callstate.app import policy_for
    from synapse.policy.service import check_alignment, check_routes
    monkeypatch.setenv("SDK_DIST", str(tmp_path))
    for flag in (None, "1"):
        get(tmp_path, monkeypatch, flag)
        a = make_app(tmp_path)
        assert ("GET /demo/simulator" in a.state.routes) == ("GET /demo/simulator" in policy_for(a)) == (flag == "1")
        check_routes(a, a.state.routes)
        check_alignment(a.state.routes, policy_for(a))


def test_a_browser_peer_is_refused_for_the_simulator_through_the_policy_middleware(tmp_path, monkeypatch):
    from tests.test_callstate_staff_wiring import peer_client
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    app = make_app(tmp_path)
    r = peer_client(app, "browser").get("/demo/simulator", headers={"X-Staff-Token": STAFF})
    assert r.status_code == 403 and "C100" not in r.text
    assert peer_client(app, "console").get("/demo/simulator", headers={"X-Staff-Token": STAFF}).status_code == 200
