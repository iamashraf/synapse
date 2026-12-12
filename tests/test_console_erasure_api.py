"""POST /api/admin/erasure and /summary: superuser only, CSRF, confirm, audited without the raw id, never echoed."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PW, FakeCallState, Env, fake_ref
from synapse.console import authz
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import CallStateDown
from synapse.console.routes_table import ROLE_PERMISSIONS

CID = "C4821"


class Fake(FakeCallState):
    def __init__(self):
        super().__init__()
        self.forgot, self.result = [], {"done": True}

    async def forget_customer(self, customer_id):
        self._go(("forget",))
        self.forgot.append(customer_id)
        if getattr(self, "lost", None):
            raise self.lost
        return self.result

    async def voice_summary(self):
        self._go(("voice",))
        return {"enrolled": 3, "opted_out": 2, "erased": 1, "customer_id": CID}


def world(tmp_path):
    cs = Fake()
    e = Env(tmp_path, calls=CallsConfig(client=cs))
    e.app.state.ctx.users.add_user("su", PW, "superuser")
    e.su, e.cs = e.session("su"), cs
    return e


def rows(e):
    return [x for x in e.audit.rows if x["action"] == "erasure.run"]


def post(c, body=None, headers=True):
    return c.post("/api/admin/erasure", json={"customer_id": CID, "confirm": True, "confirm_customer_id": CID} if body is None else body, headers=c.h if headers else {})


def test_gating_per_role(tmp_path):
    e = world(tmp_path)
    for path in ("/api/admin/erasure/summary",):
        assert e.su.get(path).status_code == 200 and e.admin.get(path).status_code == 200
        assert all(c.get(path).status_code == 403 for c in (e.sup, e.agent))
        assert TestClient(e.app, base_url=ORIGIN, raise_server_exceptions=False).get(path).status_code == 401
    assert post(e.su).status_code == 200 and post(e.admin).status_code == 200
    assert all(post(c).status_code == 403 for c in (e.sup, e.agent))
    anon = TestClient(e.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
    assert anon.post("/api/admin/erasure", json={"customer_id": CID, "confirm": True, "confirm_customer_id": CID}).status_code == 401
    assert [r for r, p in ROLE_PERMISSIONS.items() if "erasure.run" in p] == ["admin", "superuser"]
    assert e.cs.forgot == [CID, CID]


def test_csrf_required(tmp_path):
    e = world(tmp_path)
    assert post(e.su, headers=False).status_code == 403
    assert e.cs.forgot == []


OK = {"customer_id": CID, "confirm": True, "confirm_customer_id": CID}


@pytest.mark.parametrize("body", [{"customer_id": CID, "confirm_customer_id": CID}, {**OK, "confirm": False}, {**OK, "confirm": "yes"},
                                  {**OK, "confirm": 1}, {**OK, "confirm": 1.0},
                                  {"customer_id": CID, "confirm": True},
                                  {**OK, "confirm_customer_id": "C4822"}, {**OK, "confirm_customer_id": CID.lower()}, {**OK, "confirm_customer_id": CID + " "},
                                  {**OK, "confirm_customer_id": None},
                                  {"customer_id": "../x", "confirm": True, "confirm_customer_id": "../x"}, {"confirm": True}])
def test_confirm_and_id_required(tmp_path, body):
    e = world(tmp_path)
    r = post(e.su, body)
    assert r.status_code == 422 and CID not in r.text
    assert e.cs.forgot == [] and rows(e) == []


def test_audit_rows_and_no_echo(tmp_path):
    e = world(tmp_path)
    r = post(e.su)
    assert r.json() == {"done": True, "remaining": [], "customer": "C**21"}
    assert CID not in r.text and CID not in json.dumps(rows(e))
    assert [(x["action"], x["outcome"], x["reason"], x["resource"]) for x in rows(e)] == [
        ("erasure.run", "attempt", "ok", f"customer:{fake_ref(CID)}"), ("erasure.run", "success", "forgotten", f"customer:{fake_ref(CID)}")]
    from synapse.console.audit import REASONS
    assert all(x["reason"] in REASONS for x in rows(e))


def test_a_ref_store_that_cannot_answer_erases_nothing(tmp_path):
    e = world(tmp_path)
    e.cs.ref_down = True
    assert post(e.su).status_code == 503 and e.cs.forgot == []
    assert [(x["outcome"], x["reason"], x["resource"]) for x in rows(e)] == [("failure", "call_state_unavailable", "customer:unresolved")]


def test_partial_is_reported(tmp_path):
    e = world(tmp_path)
    e.cs.result = {"done": False, "remaining": ["voiceprint"]}
    r = post(e.su)
    assert r.json()["done"] is False and r.json()["remaining"] == ["voiceprint"]
    assert rows(e)[-1]["outcome"] == "failure" and rows(e)[-1]["reason"] == "partial_voiceprint"


@pytest.mark.parametrize("mode", ["down", "garbage"])
def test_call_state_failure_is_clean(tmp_path, mode):
    e = world(tmp_path)
    if mode == "down":
        e.cs.down = True
    else:
        e.cs.result = {"nonsense": 1}
    r = post(e.su)
    assert r.status_code == 503 and CID not in r.text and "Traceback" not in r.text and "1234" not in r.text
    assert rows(e)[-1]["outcome"] == "failure" and CID not in json.dumps(rows(e))


@pytest.mark.parametrize("lost", [CallStateDown("ReadTimeout"), CallStateDown("http", 502)])
def test_a_lost_erase_answer_is_outcome_unknown(tmp_path, lost):
    e = world(tmp_path)
    e.cs.lost = lost
    r = post(e.su)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown" and CID not in r.text
    assert [(x["outcome"], x["reason"]) for x in rows(e)] == [("attempt", "ok"), ("failure", "outcome unknown")]


def test_not_configured(tmp_path):
    e = Env(tmp_path)
    e.app.state.ctx.users.add_user("su", PW, "superuser")
    assert post(e.session("su")).status_code == 503


def test_summary_counts_only(tmp_path):
    e = world(tmp_path)
    r = e.su.get("/api/admin/erasure/summary")
    assert r.json() == {"enrolled": 3, "opted_out": 2, "erased": 1}
    e.cs.down = True
    assert e.su.get("/api/admin/erasure/summary").status_code == 503


def test_a_summary_that_is_not_an_object_is_503_not_a_crash(tmp_path):
    e = world(tmp_path)

    async def odd():
        return [1, 2]
    e.cs.voice_summary = odd
    assert e.su.get("/api/admin/erasure/summary").status_code == 503


def test_nav_only_for_superuser_and_admin():
    for role in ("agent", "supervisor", "flow_designer"):
        assert "/admin/privacy" not in [n["path"] for n in authz.nav(role)]
    assert all("/admin/privacy" in [n["path"] for n in authz.nav(r)] for r in ("superuser", "admin"))


def test_typed_mismatch_error_is_uniform_and_echoes_nothing(tmp_path):
    e = world(tmp_path)
    a = post(e.su, {**OK, "confirm_customer_id": "C4822"})
    b = post(e.su, {**OK, "confirm": False})
    strip = lambda r: re.sub(r'"ref":"[A-Z0-9]+"', "", r.text)
    assert a.status_code == b.status_code == 422 and strip(a) == strip(b)
    assert "C4822" not in a.text and CID not in a.text and e.cs.forgot == []


def test_rate_limited_to_three_a_minute_per_session_and_audited(tmp_path):
    e = world(tmp_path)
    assert [post(e.su).status_code for _ in range(3)] == [200, 200, 200]
    r = post(e.su)
    assert r.status_code == 429 and r.headers["Retry-After"] == "60" and CID not in r.text
    assert len(e.cs.forgot) == 3
    assert [(x["outcome"], x["reason"]) for x in rows(e)][-1] == ("denied", "rate_limit")


def test_invalid_requests_do_not_spend_the_rate_limit(tmp_path):
    e = world(tmp_path)
    assert [post(e.su, {**OK, "confirm_customer_id": "C4822"}).status_code for _ in range(5)] == [422] * 5
    assert post(e.su).status_code == 200


def test_get_on_the_erase_route_has_no_effect(tmp_path):
    e = world(tmp_path)
    assert e.su.get("/api/admin/erasure").status_code in (404, 405)
    assert e.cs.forgot == [] and rows(e) == []
