"""POST /api/customers/locks and /unlock: supervisor only (customers.unlock), the id in the body, a tail in the audit rows, never echoed."""
import asyncio
import json
import logging
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PIN, PW, FakeCallState, Env
from synapse.console.audit import REASONS
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import CallStateDown, HttpCallState, Refused
from synapse.console.routes_table import ROLE_PERMISSIONS

CID = "C4821"
OK = {"customer_id": CID, "kind": "pin", "confirm": True, "confirm_customer_id": CID}


class Fake(FakeCallState):
    def __init__(self):
        super().__init__()
        self.locks = {CID: {"pin_locked": True, "dob_locked": False}}
        self.unlocks, self.reads, self.answer, self.raise_ = [], [], None, None

    async def customer_locks(self, customer_id):
        self._go(("locks",))
        self.reads.append(customer_id)
        if self.answer is not None:
            return self.answer
        return {**self.locks.get(customer_id, {"pin_locked": False, "dob_locked": False}), "customer_id": customer_id}  # unmasked on purpose

    async def unlock(self, customer_id, kind):
        self._go(("unlock", kind))
        self.unlocks.append((customer_id, kind))
        if self.raise_ is not None:
            raise self.raise_
        if self.answer is not None:
            return self.answer
        was = self.locks.get(customer_id, {}).get(f"{kind}_locked", False)
        if was:
            self.locks[customer_id][f"{kind}_locked"] = False
        return {"unlocked": was}


def world(tmp_path):
    cs = Fake()
    e = Env(tmp_path, calls=CallsConfig(client=cs))
    e.app.state.ctx.users.add_user("su", PW, "superuser")
    e.su, e.cs = e.session("su"), cs
    return e


def rows(e, action=None):
    return [x for x in e.audit.rows if x["action"] in ((action,) if action else ("customer.unlock", "customer.locks_read"))]


def unlock(c, body=None, headers=True):
    return c.post("/api/customers/unlock", json=OK if body is None else body, headers=c.h if headers else {})


def locks(c, cid=CID, headers=True):
    return c.post("/api/customers/locks", json={"customer_id": cid}, headers=c.h if headers else {})


def clean(e, *responses):
    for r in responses:
        assert CID not in r.text and PIN not in r.text and "Traceback" not in r.text, r.text
    assert CID not in json.dumps(e.audit.rows)


# ---- gating ------------------------------------------------------------------------------------------------------
def test_only_the_supervisor_holds_customers_unlock():  # mutant: granted to admin/superuser/agent
    assert [r for r, p in ROLE_PERMISSIONS.items() if "customers.unlock" in p] == ["supervisor"]


def test_gating_per_role(tmp_path):  # mutants: route unguarded; wrong action on a route
    e = world(tmp_path)
    assert locks(e.sup).status_code == 200 and unlock(e.sup).status_code == 200
    for c in (e.admin, e.su, e.agent):
        assert locks(c).status_code == 403 and unlock(c).status_code == 403
    anon = TestClient(e.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
    assert anon.post("/api/customers/locks", json={"customer_id": CID}).status_code == 401
    assert anon.post("/api/customers/unlock", json=OK).status_code == 401
    assert e.cs.reads == [CID] and e.cs.unlocks == [(CID, "pin")]  # only the supervisor's calls reached call-state


def test_csrf_required(tmp_path):
    e = world(tmp_path)
    assert locks(e.sup, headers=False).status_code == 403 and unlock(e.sup, headers=False).status_code == 403
    assert e.cs.requests == []


def test_no_get_and_no_id_in_the_path(tmp_path):  # the id travels in the body only
    e = world(tmp_path)
    for p in ("/api/customers/locks", "/api/customers/unlock", f"/api/customers/{CID}/locks"):
        assert e.sup.get(p).status_code in (404, 405)
    assert e.cs.requests == [] and rows(e) == []


# ---- validation --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("body", [{}, {"customer_id": "../x"}, {"customer_id": "c4821"}, {"customer_id": CID + " "}, {"customer_id": 4821},
                                  {"customer_id": CID, "extra": 1}])
def test_locks_bad_id_is_422_without_an_upstream_call(tmp_path, body):
    e = world(tmp_path)
    r = e.sup.post("/api/customers/locks", json=body, headers=e.sup.h)
    assert r.status_code == 422 and e.cs.requests == [] and rows(e) == []
    clean(e, r)


@pytest.mark.parametrize("body", [{k: v for k, v in OK.items() if k != "confirm"}, {**OK, "confirm": False}, {**OK, "confirm": "yes"}, {**OK, "confirm": 1},
                                  {k: v for k, v in OK.items() if k != "confirm_customer_id"}, {**OK, "confirm_customer_id": "C4822"},
                                  {**OK, "confirm_customer_id": CID.lower()}, {**OK, "confirm_customer_id": None},
                                  {**OK, "kind": "card"}, {**OK, "kind": None}, {k: v for k, v in OK.items() if k != "kind"},
                                  {**OK, "customer_id": "../x", "confirm_customer_id": "../x"}, {**OK, "extra": 1}])
def test_unlock_unconfirmed_or_bad_is_422_without_an_upstream_call(tmp_path, body):
    e = world(tmp_path)
    r = unlock(e.sup, body)
    assert r.status_code == 422 and e.cs.requests == [] and rows(e) == []
    assert "C4822" not in r.text
    clean(e, r)


def test_mismatch_and_unconfirmed_answer_alike(tmp_path):
    e = world(tmp_path)
    a, b = unlock(e.sup, {**OK, "confirm_customer_id": "C4822"}), unlock(e.sup, {**OK, "confirm": False})
    strip = lambda r: re.sub(r'"ref":"[A-Z0-9]+"', "", r.text)  # a random support ref differs per response
    assert a.status_code == b.status_code == 422 and strip(a) == strip(b) and "value_error" in a.text  # the console never sends a validator message


# ---- answers and audit rows --------------------------------------------------------------------------------------
def test_locks_read_answers_and_audits_the_tail(tmp_path):  # mutants: upstream dict passed through; raw id in the row
    e = world(tmp_path)
    r = locks(e.sup)
    assert r.json() == {"customer": "C**21", "pin_locked": True, "dob_locked": False}
    assert [(x["outcome"], x["reason"], x["resource"]) for x in rows(e, "customer.locks_read")] == [("success", "ok", "customer:C**21")]
    clean(e, r)


def test_an_unknown_id_reads_like_a_not_locked_one(tmp_path):  # no enumeration oracle: same body, same rows
    e = world(tmp_path)
    e.cs.locks["C1234"] = {"pin_locked": False, "dob_locked": False}  # known, not locked; C9934 is unknown upstream
    known, unknown = locks(e.sup, "C1234"), locks(e.sup, "C9934")
    assert known.json() == unknown.json() == {"customer": "C**34", "pin_locked": False, "dob_locked": False}
    u1, u2 = unlock(e.sup, {**OK, "customer_id": "C1234", "confirm_customer_id": "C1234"}), unlock(e.sup, {**OK, "customer_id": "C9934", "confirm_customer_id": "C9934"})
    assert u1.status_code == u2.status_code == 200 and u1.json() == u2.json() == {"customer": "C**34", "kind": "pin", "unlocked": False}
    strip = lambda rs: [{k: v for k, v in x.items() if k != "ts"} for x in rs]
    rs = strip(rows(e))
    assert len(rs) == 6 and rs[0] == rs[1] and rs[2:4] == rs[4:6]


def test_unlock_success_rows(tmp_path):  # mutants: no attempt row; success logged as failure; unregistered reason
    e = world(tmp_path)
    r = unlock(e.sup)
    assert r.status_code == 200 and r.json() == {"customer": "C**21", "kind": "pin", "unlocked": True}
    assert [(x["outcome"], x["reason"], x["resource"]) for x in rows(e, "customer.unlock")] == [
        ("attempt", "ok", "customer:C**21"), ("success", "unlocked", "customer:C**21")]
    assert all(x["reason"] in REASONS for x in rows(e))
    clean(e, r)


def test_unlock_of_a_not_locked_id_is_200_false_with_a_failure_row(tmp_path):
    e = world(tmp_path)
    r = unlock(e.sup, {**OK, "kind": "dob"})
    assert r.status_code == 200 and r.json() == {"customer": "C**21", "kind": "dob", "unlocked": False}
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")] == [("attempt", "ok"), ("failure", "was_not_locked")]
    assert e.cs.unlocks == [(CID, "dob")]


def test_call_state_down_is_503_with_the_failure_row(tmp_path):  # mutant: upstream text (it carries a PIN) forwarded
    e = world(tmp_path)
    e.cs.down = True
    a, b = locks(e.sup), unlock(e.sup)
    assert a.status_code == b.status_code == 503 and a.json()["error"]["code"] == b.json()["error"]["code"] == "dependency_down"
    assert rows(e, "customer.locks_read")[-1]["outcome"] == "failure" and rows(e, "customer.locks_read")[-1]["reason"] == "call_state_unavailable"
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")] == [("attempt", "ok"), ("failure", "call_state_unavailable")]
    clean(e, a, b)


@pytest.mark.parametrize("how", ["shape", "lost"])
def test_a_lost_or_malformed_unlock_answer_is_outcome_unknown(tmp_path, how):  # mutant: a sent request filed as "nothing changed"
    e = world(tmp_path)
    if how == "shape":
        e.cs.answer = {"nonsense": 1, "customer_id": CID}
    else:
        e.cs.raise_ = CallStateDown("ReadTimeout")
    r = unlock(e.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown"
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")] == [("attempt", "ok"), ("failure", "outcome unknown")]
    clean(e, r)


def test_a_malformed_locks_answer_is_dependency_down(tmp_path):  # a read changed nothing
    e = world(tmp_path)
    e.cs.answer = {"pin_locked": "yes", "customer_id": CID}
    r = locks(e.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
    clean(e, r)


def test_a_call_state_refusal_is_refused_denied_and_its_text_stays_there(tmp_path):
    e = world(tmp_path)
    e.cs.raise_ = Refused(403, "forbidden", f"no for {CID} pin {PIN}")
    r = unlock(e.sup)
    assert r.status_code == 503 and "no for" not in r.text
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")] == [("attempt", "ok"), ("refused", "denied")]
    clean(e, r)


def test_not_configured(tmp_path):
    e = Env(tmp_path)
    assert locks(e.sup).status_code == 503 and unlock(e.sup).status_code == 503


# ---- rate limit --------------------------------------------------------------------------------------------------
def test_ten_lock_requests_a_minute_per_session_shared_by_both_routes(tmp_path):  # mutants: no limit; the app's 30; one per route
    e = world(tmp_path)
    assert [locks(e.sup).status_code for _ in range(5)] + [unlock(e.sup).status_code for _ in range(5)] == [200] * 10
    a, b = locks(e.sup), unlock(e.sup)
    assert a.status_code == b.status_code == 429 and a.headers["Retry-After"] == "60"
    assert a.json()["error"]["message"] == "Too many lock requests. Try again in a minute."
    assert len(e.cs.requests) == 10
    assert [(x["outcome"], x["reason"]) for x in rows(e)][-2:] == [("denied", "rate_limit")] * 2
    clean(e, a, b)


def test_invalid_requests_do_not_spend_the_limit(tmp_path):
    e = world(tmp_path)
    assert [unlock(e.sup, {**OK, "confirm_customer_id": "C4822"}).status_code for _ in range(12)] == [422] * 12
    assert unlock(e.sup).status_code == 200


def test_no_id_or_pin_in_the_logs(tmp_path, caplog):  # mutant: the id logged on a failure path
    e = world(tmp_path)
    with caplog.at_level(logging.DEBUG):
        unlock(e.sup, {**OK, "confirm_customer_id": "C4822"})
        locks(e.sup), unlock(e.sup)
        e.cs.raise_ = CallStateDown("ReadTimeout")
        unlock(e.sup)
        e.cs.raise_, e.cs.down = None, True
        locks(e.sup), unlock(e.sup)
        for _ in range(6):
            locks(e.sup)
    assert "rate_limit" in json.dumps(e.audit.rows)  # the 429 path ran
    assert CID not in caplog.text and PIN not in caplog.text and "C4822" not in caplog.text


# ---- the client: the kind picks the upstream path ----------------------------------------------------------------
@pytest.mark.parametrize("kind,path", [("pin", "/admin/customers/C4821/pin_unlock"), ("dob", "/admin/customers/C4821/dob_unlock")])
def test_kind_picks_the_upstream_path(kind, path):  # mutant: both kinds to one path
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path))
        return httpx.Response(200, json={"unlocked": True})
    cs = HttpCallState("http://cs.test", staff_token="t" * 40, client=httpx.AsyncClient(base_url="http://cs.test", transport=httpx.MockTransport(handler)))
    assert asyncio.run(cs.unlock(CID, kind)) == {"unlocked": True}
    assert seen == [("POST", path)]


def test_locks_read_upstream_path():
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path))
        return httpx.Response(200, json={"pin_locked": False, "dob_locked": True})
    cs = HttpCallState("http://cs.test", staff_token="t" * 40, client=httpx.AsyncClient(base_url="http://cs.test", transport=httpx.MockTransport(handler)))
    assert asyncio.run(cs.customer_locks(CID)) == {"pin_locked": False, "dob_locked": True}
    assert seen == [("GET", "/staff/customers/C4821/locks")]


def test_client_refuses_an_unknown_kind():
    cs = HttpCallState("http://cs.test", staff_token="t" * 40, client=httpx.AsyncClient(base_url="http://cs.test", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))))
    with pytest.raises(KeyError):
        asyncio.run(cs.unlock(CID, "card"))
