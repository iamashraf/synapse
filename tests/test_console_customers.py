"""POST /api/customers/locks and /unlock: supervisor only (customers.unlock), the id in the body, a tail in the audit rows, never echoed."""
import asyncio
import json
import logging
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PIN, PW, FakeCallState, Env, fake_ref
from synapse.console.audit import REASONS
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import CallStateDown, HttpCallState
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

    async def unlock(self, customer_id, kind, user=None):
        self._go(("unlock", kind))
        self.unlocks.append((customer_id, kind))
        self.users = [*getattr(self, "users", []), user]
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
    assert [(x["outcome"], x["reason"], x["resource"]) for x in rows(e, "customer.locks_read")] == [("success", "ok", f"customer:{fake_ref(CID)}")]
    assert "C**21" not in json.dumps(e.audit.rows)  # the row names the opaque ref, not even the tail
    clean(e, r)


def test_an_unknown_id_reads_like_a_not_locked_one(tmp_path):  # no enumeration oracle in the answer: same body
    e = world(tmp_path)
    e.cs.locks["C1234"] = {"pin_locked": False, "dob_locked": False}  # known, not locked; C9934 is unknown upstream
    e.cs.unknown_ids = {"C9934"}  # the ref store knows no C9934: its rows say customer:unknown (audit readers only)
    known, unknown = locks(e.sup, "C1234"), locks(e.sup, "C9934")
    assert known.json() == unknown.json() == {"customer": "C**34", "pin_locked": False, "dob_locked": False}
    u1, u2 = unlock(e.sup, {**OK, "customer_id": "C1234", "confirm_customer_id": "C1234"}), unlock(e.sup, {**OK, "customer_id": "C9934", "confirm_customer_id": "C9934"})
    assert u1.status_code == u2.status_code == 200 and u1.json() == u2.json() == {"customer": "C**34", "kind": "pin", "unlocked": False}
    strip = lambda rs: [{k: v for k, v in x.items() if k not in ("ts", "resource")} for x in rs]
    rs = strip(rows(e))
    assert len(rs) == 6 and rs[0] == rs[1] and rs[2:4] == rs[4:6]
    assert [x["resource"] for x in rows(e)] == [f"customer:{fake_ref('C1234')}", "customer:unknown"] + [f"customer:{fake_ref('C1234')}"] * 2 + ["customer:unknown"] * 2


def test_unlock_success_rows(tmp_path):  # mutants: no attempt row; success logged as failure; unregistered reason
    e = world(tmp_path)
    r = unlock(e.sup)
    assert r.status_code == 200 and r.json() == {"customer": "C**21", "kind": "pin", "unlocked": True}
    assert [(x["outcome"], x["reason"], x["resource"]) for x in rows(e, "customer.unlock")] == [
        ("attempt", "ok", f"customer:{fake_ref(CID)}"), ("success", "unlocked", f"customer:{fake_ref(CID)}")]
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


def test_not_configured(tmp_path):
    e = Env(tmp_path)
    assert locks(e.sup).status_code == 503 and unlock(e.sup).status_code == 503


# ---- rate limit --------------------------------------------------------------------------------------------------
def test_three_unlocks_a_minute_per_session_and_reads_do_not_spend_them(tmp_path):  # mutants: no limit; the app's 30; one shared limiter
    e = world(tmp_path)
    assert [locks(e.sup).status_code for _ in range(10)] == [200] * 10  # ten reads still leave every unlock
    assert [unlock(e.sup).status_code for _ in range(3)] == [200] * 3
    r = unlock(e.sup)
    assert r.status_code == 429 and r.headers["Retry-After"] == "60"
    assert r.json()["error"]["message"] == "Too many unlocks. Try again in a minute."
    assert len(e.cs.unlocks) == 3
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")][-1] == ("denied", "rate_limit")
    clean(e, r)


def test_ten_lock_reads_a_minute_per_session(tmp_path):
    e = world(tmp_path)
    assert [locks(e.sup).status_code for _ in range(10)] == [200] * 10
    r = locks(e.sup)
    assert r.status_code == 429 and r.json()["error"]["message"] == "Too many lock checks. Try again in a minute."
    assert len(e.cs.reads) == 10 and unlock(e.sup).status_code == 200  # a full read limit leaves the unlocks
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.locks_read")][-1] == ("denied", "rate_limit")
    clean(e, r)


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
        for _ in range(2):
            unlock(e.sup)  # the 4th and 5th unlock: the 429 path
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


# ---- through the real client: what a supervisor sees for each upstream answer --------------------------------------
def real(tmp_path, handler):
    def with_refs(req):  # the ref store answers; every other route gets the test's handler
        if req.url.path == "/staff/customers/ref":
            return httpx.Response(200, json={"ref": fake_ref(json.loads(req.content)["customer_id"])})
        return handler(req)
    cs = HttpCallState("http://cs.test", staff_token="t" * 40, client=httpx.AsyncClient(base_url="http://cs.test", transport=httpx.MockTransport(with_refs)))
    return Env(tmp_path, calls=CallsConfig(client=cs))


def answer(status=200, body=None, exc=None):
    def handler(req):
        if exc is not None:
            raise exc("planted " + PIN, request=req)
        return httpx.Response(status, json={"unlocked": True, "pin_locked": False, "dob_locked": False} if body is None else body)
    return handler


@pytest.mark.parametrize("handler", [answer(500), answer(502), answer(503), answer(504), answer(exc=httpx.ReadTimeout), answer(exc=httpx.WriteTimeout),
                                     answer(body={"nonsense": CID}), answer(body=[CID])],
                         ids=["500", "502", "503", "504", "read_timeout", "write_timeout", "bad_shape", "not_a_dict"])
def test_unlock_after_the_request_went_out_is_outcome_unknown(tmp_path, handler):  # call-state commits the unlock before its own audit row
    e = real(tmp_path, handler)
    r = unlock(e.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown"
    assert r.json()["error"]["message"] == "The unlock result is not known. Check the lock status before trying again."
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")] == [("attempt", "ok"), ("failure", "outcome unknown")]
    clean(e, r)


def test_unlock_that_never_reached_call_state_is_down(tmp_path):
    e = real(tmp_path, answer(exc=httpx.ConnectError))
    r = unlock(e.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")] == [("attempt", "ok"), ("failure", "call_state_unavailable")]
    clean(e, r)


@pytest.mark.parametrize("handler", [answer(500), answer(504), answer(exc=httpx.ReadTimeout), answer(body={"pin_locked": "yes"})])
def test_a_failed_lock_read_is_down(tmp_path, handler):  # a read changed nothing
    e = real(tmp_path, handler)
    r = locks(e.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
    assert rows(e, "customer.locks_read")[-1]["reason"] == "call_state_unavailable"
    clean(e, r)


def test_an_upstream_403_is_not_configured(tmp_path):  # call-state refusing the console identity: the staff token setting, never a 401/403 to the user
    e = real(tmp_path, answer(403, {"error": {"code": "forbidden", "message": f"no for {CID}"}}))
    r = unlock(e.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "not_configured" and "no for" not in r.text
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")] == [("attempt", "ok"), ("failure", "call_state_unavailable")]
    clean(e, r)


def test_no_id_in_any_log_record_through_the_real_client(tmp_path, caplog, request):  # httpx's INFO line carries the upstream path
    lg = logging.getLogger("httpx")
    request.addfinalizer(lambda old=lg.level: lg.setLevel(old))
    lg.setLevel(logging.NOTSET)  # undo the import-time quieting (workers.common): building the app must quiet it again
    e = real(tmp_path, answer())
    with caplog.at_level(logging.DEBUG):
        assert locks(e.sup).status_code == 200 and unlock(e.sup).status_code == 200
        unlock(e.sup, {**OK, "confirm_customer_id": "C4822"})
    assert all(CID not in r.getMessage() and PIN not in r.getMessage() and "C4822" not in r.getMessage() for r in caplog.records)
    assert CID not in caplog.text


# ---- separation of duties (ADR 0081): call-state refuses a supervisor who handled the customer's call ---------------
def test_the_console_names_its_supervisor_to_call_state(tmp_path):
    seen = []

    def handler(req):
        seen.append(req.headers.get("X-Staff-User"))
        return httpx.Response(200, json={"unlocked": True})
    e = real(tmp_path, handler)
    assert unlock(e.sup).status_code == 200
    assert seen == ["sam"]


def test_a_supervisor_who_handled_the_customers_call_is_refused_with_a_fixed_line(tmp_path):
    e = real(tmp_path, answer(403, {"error": {"code": "separation_of_duties", "message": f"planted {CID}"}}))
    r = unlock(e.sup)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "separation_of_duties")
    assert r.json()["error"]["message"] == "You handled a call of this customer, so another supervisor must unlock it."
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")] == [("attempt", "ok"), ("refused", "own_call_unlock")]
    clean(e, r)


# ---- resolve: an audit row's ref back to the person (audit.read) ----------------------------------------------------
def resolve(c, ref):
    return c.post("/api/customers/resolve", json={"ref": ref}, headers=c.h)


def test_resolve_is_for_audit_readers_and_audited_without_the_answer(tmp_path):
    e = world(tmp_path)
    e.cs.known_ids = {CID}
    ref = fake_ref(CID)
    assert resolve(e.agent, ref).status_code == 403
    for c in (e.sup, e.admin, e.su):  # admin holds audit.read since ADR 0157
        r = resolve(c, ref)
        assert r.status_code == 200 and r.json() == {"ref": ref, "customer_id": CID, "display_name": "Demo Person", "status": "active"}
    got = rows(e, "customer.resolve")
    assert [(x["outcome"], x["reason"], x["resource"]) for x in got] == [("success", "ok", f"customer:{ref}")] * 3
    assert CID not in json.dumps(e.audit.rows) and "Demo Person" not in json.dumps(e.audit.rows)


def test_resolve_refuses_a_bad_ref_and_reports_an_unknown_one(tmp_path):
    e = world(tmp_path)
    for bad in ("C4821", "cus_" + "z" * 29, "cus_" + "1" * 30):
        assert resolve(e.sup, bad).status_code == 422
    r = resolve(e.sup, fake_ref("C1111"))
    assert r.status_code == 404 and [x["reason"] for x in rows(e, "customer.resolve")] == ["not found"]
    e.cs.ref_down = True
    assert resolve(e.sup, fake_ref("C1111")).status_code == 503


def test_resolve_is_rate_limited(tmp_path):
    e = world(tmp_path)
    codes = [resolve(e.sup, fake_ref("C1111")).status_code for _ in range(11)]
    assert codes[:10] == [404] * 10 and codes[10] == 429 and rows(e, "customer.resolve")[-1]["reason"] == "rate_limit"


def test_a_separation_lookup_call_state_cannot_make_is_down_and_nothing_was_done(tmp_path):
    e = real(tmp_path, answer(503, {"error": {"code": "unavailable", "message": "State is not available."}}))
    r = unlock(e.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
    assert [(x["outcome"], x["reason"]) for x in rows(e, "customer.unlock")] == [("attempt", "ok"), ("failure", "call_state_unavailable")]
