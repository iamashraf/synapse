"""POST /api/admin/erasure and /summary: superuser only, CSRF, confirm, audited without the raw id, never echoed."""
import json

import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PW, FakeCallState, Env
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
    return c.post("/api/admin/erasure", json={"customer_id": CID, "confirm": True} if body is None else body, headers=c.h if headers else {})


def test_gating_per_role(tmp_path):  # mutants: erasure granted to admin/supervisor/agent; route left unguarded
    e = world(tmp_path)
    for path in ("/api/admin/erasure/summary",):
        assert e.su.get(path).status_code == 200
        assert all(c.get(path).status_code == 403 for c in (e.admin, e.sup, e.agent))
        assert TestClient(e.app, base_url=ORIGIN, raise_server_exceptions=False).get(path).status_code == 401
    assert post(e.su).status_code == 200
    assert all(post(c).status_code == 403 for c in (e.admin, e.sup, e.agent))
    anon = TestClient(e.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
    assert anon.post("/api/admin/erasure", json={"customer_id": CID, "confirm": True}).status_code == 401
    assert [r for r, p in ROLE_PERMISSIONS.items() if "admin.erasure.run" in p] == ["superuser"]
    assert e.cs.forgot == [CID]  # only the superuser's call reached call-state


def test_csrf_required(tmp_path):  # mutant: CSRF check skipped
    e = world(tmp_path)
    assert post(e.su, headers=False).status_code == 403
    assert e.cs.forgot == []


@pytest.mark.parametrize("body", [{"customer_id": CID}, {"customer_id": CID, "confirm": False}, {"customer_id": CID, "confirm": "yes"},
                                  {"customer_id": "../x", "confirm": True}, {"confirm": True}])  # mutant: confirm optional / id unchecked
def test_confirm_and_id_required(tmp_path, body):
    e = world(tmp_path)
    r = post(e.su, body)
    assert r.status_code == 422 and CID not in r.text
    assert e.cs.forgot == [] and rows(e) == []


def test_audit_rows_and_no_echo(tmp_path):  # mutants: raw id in audit resource; id echoed in response; unregistered reason
    e = world(tmp_path)
    r = post(e.su)
    assert r.json() == {"done": True, "remaining": [], "customer": "C**21"}
    assert CID not in r.text and CID not in json.dumps(rows(e))
    assert [(x["action"], x["outcome"], x["reason"], x["resource"]) for x in rows(e)] == [
        ("erasure.run", "attempt", "ok", "customer:C**21"), ("erasure.run", "success", "forgotten", "customer:C**21")]
    from synapse.audit.reasons import registered
    assert all(registered(x["reason"]) for x in rows(e))


def test_partial_is_reported(tmp_path):  # mutant: partial reported as done
    e = world(tmp_path)
    e.cs.result = {"done": False, "remaining": ["voiceprint"]}
    r = post(e.su)
    assert r.json()["done"] is False and r.json()["remaining"] == ["voiceprint"]
    assert rows(e)[-1]["outcome"] == "failure" and rows(e)[-1]["reason"] == "partial: voiceprint"


@pytest.mark.parametrize("mode", ["down", "garbage"])
def test_call_state_failure_is_clean(tmp_path, mode):  # mutant: upstream text / id in the error
    e = world(tmp_path)
    if mode == "down":
        e.cs.down = True
    else:
        e.cs.result = {"nonsense": 1}
    r = post(e.su)
    assert r.status_code == 503 and CID not in r.text and "Traceback" not in r.text and "1234" not in r.text
    assert rows(e)[-1]["outcome"] == "failure" and CID not in json.dumps(rows(e))


def test_not_configured(tmp_path):
    e = Env(tmp_path)
    e.app.state.ctx.users.add_user("su", PW, "superuser")
    assert post(e.session("su")).status_code == 503


def test_summary_counts_only(tmp_path):  # mutant: upstream dict passed through
    e = world(tmp_path)
    r = e.su.get("/api/admin/erasure/summary")
    assert r.json() == {"enrolled": 3, "opted_out": 2, "erased": 1}
    e.cs.down = True
    assert e.su.get("/api/admin/erasure/summary").status_code == 503


def test_nav_only_for_superuser():  # mutant: nav roles widened / permission given to admin
    for role in ("agent", "supervisor", "admin"):
        assert "/admin/privacy" not in [n["path"] for n in authz.nav(role)]
    assert "/admin/privacy" in [n["path"] for n in authz.nav("superuser")]
