"""Forget me: the call-state action (memory, then voiceprint), the staff endpoint, the spoken flow, and the memory-save skip.

The memory service is the real app behind a TestClient; call-state reaches it through `memory_delete`, as the stack does
over HTTP. Text the caller said or a template digit must never reach the audit log."""
import functools
import json
import re
import time

import httpx
import pytest
from fake_llm import FakeLLM, call
from fastapi.testclient import TestClient
from test_memory import FakeCallState, auth, save
from test_voice_callstate import (yes, ORIGIN, STAFF, staff_file, dob, keypad, make_env, record, second_call, unit, voice)
import virtual_clock
from verify_harness import verify_harness
from voice_session import Speech
from voiceprint_fakes import FakeEmbedder

from livekit.agents import llm
from synapse.pki.spec import AGENTS
from synapse.callstate.app import http_memory_delete
from synapse.callstate.customer_refs import is_ref
from test_callstate_policy import all_rows, chain_rows, make_chain, short_secret_text
from synapse.demo_secrets import DEMO_DOBS
from synapse.memory.app import create_app as create_memory
from synapse.callstate.voiceprints import VoicePrints
from synapse.tls.asgi import PolicyMiddleware
from synapse.tls.policies import CALLSTATE, MEMORY
from synapse.workers import lines
from synapse.workers.common import save_call_memory
from seed_agents import FrontDoor

SAVED = "I lost my debit card in Paris on the ninth of March"


def sync(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        virtual_clock.run(fn(*a, **kw))  # simulated time (tests/virtual_clock.py)
    return wrapper


class Memory:
    """The real memory service plus a switch to make its delete fail."""

    def __init__(self, tmp_path):
        self.c = TestClient(create_memory(FakeCallState(), str(tmp_path / "m.db")))
        self.down = 0  # the next `down` delete requests fail

    def __call__(self, customer_id: str) -> int:
        if self.down:
            self.down -= 1
            raise httpx.ConnectError("down")
        r = self.c.delete(f"/customers/{customer_id}/memory", headers=STAFF)  # as http_memory_delete sends it
        r.raise_for_status()
        return r.json()["deleted"]

    def rows(self, call="a") -> list:
        return self.c.get(f"/calls/{call}/memory", headers=auth(call)).json()["entries"]


@pytest.fixture
def mem(tmp_path):
    m = Memory(tmp_path)
    assert save(m.c, "a", SAVED).status_code == 200 and save(m.c, "b", "other customer").status_code == 200
    return m


@pytest.fixture
def env(tmp_path, mem):  # a voice-only call: voice_verified
    e = make_env(tmp_path, memory_delete=mem)
    assert voice(e, "C1001", unit(0)).json() == {"verified": True}
    return e


@pytest.fixture
def env_strong(tmp_path, mem):  # keypad-verified: strong_verified
    e = make_env(tmp_path, memory_delete=mem)
    assert keypad(e).status_code == 200 and record(e)["tier"] == "strong_verified"
    return e


def forget(e):
    return e.c.post(f"/calls/{e.id}/forget", headers=e.auth)


def said_forget(e):
    yes(e, "everything")  # the worker records the caller's spoken yes first
    return forget(e)


def audit(e):
    return [json.loads(line) for line in e.audit_path.read_text().splitlines()]


def test_forget_removes_memory_and_voiceprint(env_strong, mem):
    assert said_forget(env_strong).json() == {"done": True}
    assert mem.rows() == [] and mem.rows("b") != []  # only this customer's rows
    assert "C1001" not in env_strong.vp._t


def test_voice_no_longer_matches_after_forget(env_strong):
    said_forget(env_strong)
    other = second_call(env_strong)
    assert voice(other, "C1001", unit(0)).json() == {"verified": False, "attempts_left": 2}


def test_new_verified_call_recalls_nothing_after_forget(env_strong, mem):
    said_forget(env_strong)
    other = second_call(env_strong)
    assert keypad(other).status_code == 200 and record(other)["tier"] == "strong_verified"
    assert mem.rows() == []  # what the second call's recall returns: the memory service holds nothing for C1001


def test_unverified_or_voice_only_caller_refused(env, mem, tmp_path):
    r = forget(env)
    assert r.status_code == 403 and r.json()["detail"] == "tier too low"
    assert mem.rows() != [] and "C1001" in env.vp._t
    assert audit(env)[-1]["action"] == "forget_me" and audit(env)[-1]["outcome"] == "refused"
    fresh = second_call(env)  # no customer at all
    assert forget(fresh).status_code == 403


def test_a_worker_that_skips_the_yes_deletes_nothing(env_strong, mem):
    r = forget(env_strong)
    assert r.status_code == 403 and r.json()["detail"] == "not confirmed"
    assert mem.rows() != [] and "C1001" in env_strong.vp._t
    last = audit(env_strong)[-1]
    assert (last["action"], last["outcome"], last["reason"]) == ("forget_me", "refused", "not confirmed")


def test_memory_failure_leaves_everything_and_reports_partial(env_strong, mem):
    mem.down = 2  # the first try and its one retry
    assert said_forget(env_strong).json() == {"done": False, "remaining": ["memory"]}
    assert "C1001" in env_strong.vp._t and mem.rows() != []  # the caller can still verify by voice to retry
    assert audit(env_strong)[-1]["outcome"] == "refused" and audit(env_strong)[-1]["reason"] == "partial: memory"


def test_one_failed_memory_try_is_retried(env_strong, mem):
    mem.down = 1
    assert said_forget(env_strong).json() == {"done": True} and mem.rows() == []


def test_voiceprint_failure_after_memory_success_is_reported_and_retry_finishes(env_strong, mem, monkeypatch):
    real, fails = env_strong.vp.delete, [True]

    def flaky(cid):
        if fails:
            fails.pop()
            raise OSError("disk")
        return real(cid)
    monkeypatch.setattr(env_strong.vp, "delete", flaky)
    assert said_forget(env_strong).json() == {"done": False, "remaining": ["voiceprint"]}
    assert mem.rows() == []
    assert audit(env_strong)[-1]["reason"] == "partial: voiceprint"
    assert said_forget(env_strong).json() == {"done": True}  # the retry repeats only what remains


def test_forget_is_idempotent(env_strong):
    assert said_forget(env_strong).json() == {"done": True} and said_forget(env_strong).json() == {"done": True}


def test_audit_records_the_request_without_content(env_strong):
    said_forget(env_strong)
    row = audit(env_strong)[-1]
    assert (row["action"], row["outcome"], row["reason"]) == ("forget_me", "allowed", "forgotten: memory and voiceprint")
    from synapse.audit.reasons import registered
    assert registered(row["reason"])  # the chain row keeps it: no count, so no digit
    text = env_strong.audit_path.read_text()
    assert "Paris" not in text and "1.0" not in text


def as_peer(app, policy, peer):
    """The app behind the mutual-TLS route policy, with `peer` as the identity the certificate gave."""
    guard = PolicyMiddleware(app, policy)

    async def asgi(scope, receive, send):
        if scope["type"] == "http":
            scope = {**scope, "state": {"peer": peer}}
        await guard(scope, receive, send)
    return asgi


def test_admin_forget_needs_the_staff_identity(env_strong, mem):
    path = "/admin/customers/C1001/forget"
    for peer in ("agent", "browser", None):
        c = TestClient(as_peer(env_strong.app, CALLSTATE, peer), base_url=ORIGIN, headers={"Origin": ORIGIN})
        assert c.post(path, headers=STAFF).status_code == 403
    assert mem.rows() != [] and "C1001" in env_strong.vp._t
    staff = TestClient(as_peer(env_strong.app, CALLSTATE, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert staff.post(path, headers=STAFF).json() == {"done": True}
    assert mem.rows() == [] and "C1001" not in env_strong.vp._t
    row = audit(env_strong)[-1]
    assert row["action"] == "forget_me" and row["actor"] == "retention" and is_ref(row["customer_id"])  # a typed id: its opaque ref only
    assert staff.post(path, headers=STAFF).json() == {"done": True}  # idempotent, same shape


def test_admin_forget_accepts_the_console_peer_and_only_it_besides_retention(env_strong, mem):
    """The real policy middleware and decider (no fakes): the console's certificate may erase (the /admin/privacy page); no other peer."""
    path = "/admin/customers/C1001/forget"
    for peer in ("agent", "callstate", "memory", "browser", "observer", "e2e", None):
        c = TestClient(as_peer(env_strong.app, CALLSTATE, peer), base_url=ORIGIN, headers={"Origin": ORIGIN})
        assert c.post(path, headers=STAFF).status_code == 403, peer
    assert mem.rows() != [] and "C1001" in env_strong.vp._t
    c = TestClient(as_peer(env_strong.app, CALLSTATE, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post(path, headers={"X-Staff-Token": "x" * 40}).status_code == 403  # the console still needs the staff token
    assert c.post(path, headers=STAFF).json() == {"done": True}
    assert mem.rows() == [] and "C1001" not in env_strong.vp._t
    assert audit(env_strong)[-1]["actor"] == "console"
    unlock = TestClient(as_peer(env_strong.app, CALLSTATE, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    for kind in ("dob", "pin"):  # the console's lock page may lift either lock too (nothing is locked here)
        assert unlock.post(f"/admin/customers/C1001/{kind}_unlock", headers={**STAFF, "X-Staff-Id": "sup-0001"}).json() == {"unlocked": False}  # the console names its supervisor


@pytest.mark.parametrize("kind", ["dob", "pin"])
def test_the_unlocks_accept_retention_and_the_console_and_no_other_peer(env_strong, kind):
    """The real route policy and decider: P34 names retention and the console (the supervisor's lock page), nobody else."""
    path = f"/admin/customers/C1001/{kind}_unlock"
    for peer in ("agent", "memory", "callstate", "browser", "observer", "e2e", "knowledge", None):
        c = TestClient(as_peer(env_strong.app, CALLSTATE, peer), base_url=ORIGIN, headers={"Origin": ORIGIN})
        assert c.post(path, headers=STAFF).status_code == 403, peer
    for peer in ("retention", "console"):
        c = TestClient(as_peer(env_strong.app, CALLSTATE, peer), base_url=ORIGIN, headers={"Origin": ORIGIN})
        assert c.post(path, headers={"X-Staff-Token": "x" * 40}).status_code == 403  # still needs the staff token
        assert c.post(path, headers={**STAFF, "X-Staff-Id": "sup-0001"} if peer == "console" else STAFF).json() == {"unlocked": False}
    assert [r["actor"] for r in audit(env_strong) if r["action"] == f"{kind}_unlock"] == ["retention", "console"]


def test_the_lock_read_is_the_consoles_alone(env_strong):
    """Staff only: no customer (browser), worker or retention peer reaches it, and the console still needs the staff token."""
    path = "/staff/customers/C1001/locks"
    for peer in ("agent", "memory", "browser", "observer", "e2e", "retention", None):
        c = TestClient(as_peer(env_strong.app, CALLSTATE, peer), base_url=ORIGIN, headers={"Origin": ORIGIN})
        assert c.get(path, headers=STAFF).status_code == 403, peer
    c = TestClient(as_peer(env_strong.app, CALLSTATE, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.get(path, headers={"X-Staff-Token": "x" * 40}).status_code == 403
    assert c.get(path, headers=STAFF).json() == {"pin_locked": False, "dob_locked": False}


def test_admin_forget_and_unlock_with_no_peer_are_refused_on_plain_http(env_strong, mem):
    for path in ("/admin/customers/C1001/forget", "/admin/customers/C1001/dob_unlock", "/admin/customers/C1001/pin_unlock"):
        assert env_strong.c.post(path, headers=STAFF).status_code == 403  # even with the staff token: no stand-in for retention
    assert mem.rows() != [] and "C1001" in env_strong.vp._t
    assert env_strong.c.get("/healthz").status_code == 200  # an unaffected static route still works with no peer


def test_admin_forget_reports_partial_and_rejects_a_bad_id(env_strong, mem):
    mem.down = 2
    c = TestClient(as_peer(env_strong.app, CALLSTATE, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": False, "remaining": ["memory"]}
    assert c.post("/admin/customers/not%20an%20id/forget", headers=STAFF).status_code == 422


def test_the_worker_route_is_for_the_agent_identity():
    assert CALLSTATE["POST /calls/{call_id}/forget"] == AGENTS
    assert MEMORY["DELETE /customers/{customer_id}/memory"] == {"callstate", "retention"}


def test_http_memory_delete_calls_the_route_and_raises_on_failure():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("authorization"), request.headers.get("x-staff-token")))
        return httpx.Response(200 if request.url.path.endswith("C1001/memory") else 500, json={"deleted": 3})
    delete = http_memory_delete("http://memory:8801", transport=httpx.MockTransport(handler))
    assert delete("C1001") == 3 and seen == [("DELETE", "/customers/C1001/memory", None, STAFF["X-Staff-Token"])]
    with pytest.raises(httpx.HTTPStatusError):
        delete("C1002")


def through(app):
    """A sync transport that hands each request to `app` (the real memory service)."""
    c = TestClient(app)

    def handler(r):
        a = c.request(r.method, r.url.path, headers=dict(r.headers))
        return httpx.Response(a.status_code, content=a.content)
    return httpx.MockTransport(handler)


def test_http_memory_delete_and_the_memory_service_agree_on_the_token(mem, monkeypatch):
    assert http_memory_delete("http://memory:8801", transport=through(mem.c.app))("C1001") == 1
    monkeypatch.delenv("STAFF_TOKEN_FILE")  # call-state holds no token: it sends none and memory refuses
    with pytest.raises(httpx.HTTPStatusError) as e:
        http_memory_delete("http://memory:8801", transport=through(mem.c.app))("C1002")
    assert e.value.response.status_code == 403 and mem.rows("b") != []


# the spoken flow

def spoken(tmp_path, tier="strong_verified", **kw):
    m = Memory(tmp_path)
    save(m.c, "a", SAVED)
    return m, verify_harness(tmp_path, embedder=FakeEmbedder(unit(0)), enrolled={"C1001": unit(0)}, tier=tier,
                             memory_delete=m, **kw)


def ask(*replies, gap=9.0):
    return [Speech("delete my saved data", 0.5, 2.0)] + [Speech(t, 0.5 + (i + 1) * gap, 2.0 + (i + 1) * gap)
                                                       for i, t in enumerate(replies)]


def asks_to_forget(tier="strong_verified") -> FakeLLM:
    """The model's reply is keyed on the last item of its request. A verified caller's request ends in the call system's
    note (the first, early request on the caller's words is dropped), so the call is scripted under both keys."""
    note = llm.ChatMessage(role="system", content=[lines.verification_note(tier), lines.SYSTEM_LINES_NOTE])
    return FakeLLM([call("delete my saved data", "forget_me", scope="everything"), call(note.text_content, "forget_me", scope="everything")])


@sync
async def test_spoken_forget_reads_back_then_deletes_on_strict_yes(tmp_path):
    m, h = spoken(tmp_path)
    llm = asks_to_forget()
    r = await h.run(FrontDoor(), ask("yes please"), llm=llm, settle=4.0)
    said = " ".join(r.said)
    assert lines.FORGET_READBACK in said and lines.FORGET_OK in said and lines.FORGET_PARTIAL not in said
    assert m.rows() == [] and "C1001" not in h.vp._t
    assert all("yes please" not in req for req in r.requests)  # the model never sees the yes
    assert h.deps.forgotten is True


@sync
@pytest.mark.parametrize("replies", [["no"], ["what about my card", "what about my card"]])
async def test_spoken_forget_no_or_unrelated_reply_deletes_nothing(tmp_path, replies):
    m, h = spoken(tmp_path)
    llm = asks_to_forget()
    r = await h.run(FrontDoor(), ask(*replies), llm=llm, settle=4.0)
    assert lines.FORGET_READBACK in " ".join(r.said) and lines.FORGET_OK not in " ".join(r.said)
    assert m.rows() != [] and "cancelled" in r.history and h.deps.forgotten is False


@sync
async def test_spoken_forget_partial_speaks_the_partial_line(tmp_path):
    m, h = spoken(tmp_path)
    m.down = 2
    llm = asks_to_forget()
    r = await h.run(FrontDoor(), ask("yes"), llm=llm, settle=4.0)
    said = " ".join(r.said)
    assert lines.FORGET_PARTIAL in said and lines.FORGET_OK not in said and "partial" in r.history
    assert m.rows() != [] and h.deps.forgotten is True  # data may remain, but the hang-up save must not write this call back


@sync
async def test_spoken_forget_refused_below_strong(tmp_path):
    m, h = spoken(tmp_path, tier="voice_verified")
    llm = asks_to_forget("voice_verified")
    r = await h.run(FrontDoor(), ask(), llm=llm, settle=3.0)
    said = " ".join(r.said)
    assert lines.FORGET_REFUSED in said and lines.FORGET_READBACK not in said
    assert "not verified enough" in r.history and m.rows() != []


@sync
async def test_nothing_is_saved_at_hang_up_after_a_forget(tmp_path, monkeypatch):
    import synapse.workers.common as common
    monkeypatch.setattr(common, "make_async_sdk", lambda role: (_ for _ in ()).throw(RuntimeError("no model in this test")))  # the summary step fails fast, off the network
    from types import SimpleNamespace
    saved = []

    class Mem:
        call_id = "c1"

        async def save(self, kind, text):
            saved.append(kind)
    msg = SimpleNamespace(role="user", text_content="delete my saved data")
    session = SimpleNamespace(history=SimpleNamespace(messages=lambda: [msg]), userdata=SimpleNamespace(forgotten=True))
    await save_call_memory(session, Mem())
    assert saved == []
    session.userdata.forgotten = False
    await save_call_memory(session, Mem())
    assert saved[:1] == ["transcript"]


def test_the_forget_tool_is_on_the_front_door_only():
    assert "forget_me" in [t.id for t in FrontDoor().tools]


def test_forget_needs_the_callers_current_sid(env_strong, mem):
    token = {"Authorization": env_strong.auth["Authorization"]}
    assert env_strong.c.post(f"/calls/{env_strong.id}/forget", headers=token).status_code == 403
    r = env_strong.c.post(f"/calls/{env_strong.id}/forget", headers={**token, "X-Caller-Sid": "PA_second"})
    assert r.status_code == 409 and r.json()["reverify"] is True
    assert mem.rows() != [] and "C1001" in env_strong.vp._t


def test_forget_refused_on_an_ended_call(env_strong, mem):
    env_strong.c.post(f"/calls/{env_strong.id}/end", headers=env_strong.auth)
    assert forget(env_strong).status_code == 409
    assert mem.rows() != [] and "C1001" in env_strong.vp._t


def test_admin_forget_needs_the_staff_token_on_plain_http(env_strong, mem):
    staff = TestClient(as_peer(env_strong.app, CALLSTATE, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    for c in (env_strong.c, staff):  # no peer: the decider refuses; the retention peer: the handler's token check refuses
        for h in ({}, {"X-Staff-Token": "x" * 40}):
            assert c.post("/admin/customers/C1001/forget", headers=h).status_code == 403
    assert mem.rows() != [] and "C1001" in env_strong.vp._t


def test_the_wording_says_only_what_forget_deletes():
    for text in (lines.FORGET_READBACK, lines.FORGET_OK):
        assert "call history" not in text and "voice profile" in text and "earlier calls" in text


def test_admin_forget_outcome_rows_allowed_and_refused_without_secrets(env_strong, mem):
    c = TestClient(as_peer(env_strong.app, CALLSTATE, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    mem.down = 2
    assert c.post("/admin/customers/C1001/forget", headers=STAFF).json()["done"] is False
    assert c.post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    rows = [r for r in audit(env_strong) if r["action"] == "forget_me"]
    ref = rows[0]["customer_id"]  # a partial forget keeps the mapping: both rows name the same ref
    assert is_ref(ref) and [(r["outcome"], r["customer_id"], r["call_id"]) for r in rows] == [("refused", ref, None), ("allowed", ref, None)]
    assert "Paris" not in env_strong.audit_path.read_text() and STAFF["X-Staff-Token"] not in env_strong.audit_path.read_text()


def test_probe_admin_forget_without_identity_or_token_wipes_nothing(env_strong, mem):  # c0 M1
    c = TestClient(as_peer(env_strong.app, CALLSTATE, None), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post("/admin/customers/C1001/forget").status_code in (401, 403)
    assert env_strong.c.post("/admin/customers/C1001/forget").status_code in (401, 403)
    assert mem.rows() != [] and "C1001" in env_strong.vp._t


def test_probe_forget_after_end_with_an_intruder_sid_is_refused(env_strong, mem):  # c0 M2
    token = {"Authorization": env_strong.auth["Authorization"]}
    env_strong.c.post(f"/calls/{env_strong.id}/end", headers=env_strong.auth)
    r = env_strong.c.post(f"/calls/{env_strong.id}/forget", headers={**token, "X-Caller-Sid": "PA_intruder"})
    assert r.status_code in (409, 403)
    assert mem.rows() != [] and "C1001" in env_strong.vp._t


def test_an_unusable_tls_client_folder_does_not_stop_startup_and_the_first_delete_fails_closed(tmp_path, monkeypatch, caplog):
    empty = tmp_path / "tls-client"
    empty.mkdir()
    monkeypatch.setenv("TLS_CLIENT_DIR", str(empty))
    with caplog.at_level("WARNING"):
        e = make_env(tmp_path)  # the default http_memory_delete: no memory_delete given
    assert any("memory delete client unavailable" in r.getMessage() for r in caplog.records)
    with pytest.raises(Exception):
        http_memory_delete("http://memory:8801")("C1001")  # never a plain-HTTP fallback
    staff = TestClient(as_peer(e.app, CALLSTATE, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert staff.post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": False, "remaining": ["memory"]}
    assert "C1001" in e.vp._t  # nothing past the memory step ran


def chained(tmp_path, mem):
    """A keypad-verified call whose app writes the audit chain, and the chain."""
    e = make_env(tmp_path, memory_delete=mem, audit_chain=make_chain(tmp_path))
    assert keypad(e).status_code == 200
    return e, e.app.state.chain


def test_a_partial_forget_me_records_an_error_outcome_and_a_full_one_ok(tmp_path, mem):
    e, chain = chained(tmp_path, mem)
    mem.down = 2
    assert said_forget(e).json()["done"] is False
    assert said_forget(e).json() == {"done": True}
    assert [(r["decision"], r["reason"]) for r in chain_rows(chain, kind="outcome", action="call.forget_me")] == [
        ("error", "partial: memory"), ("ok", "")]  # the forgets only: a recorded yes is its own action
    assert [r["decision"] for r in chain_rows(chain, kind="outcome", action="call.forget_confirm")] == ["ok", "ok"]
    assert [(r["action"], r["reason"]) for r in audit(e) if r["action"] in ("forget_confirm", "forget_me")] == [
        ("forget_confirm", "everything"), ("forget_me", "partial: memory"), ("forget_confirm", "everything"),
        ("forget_me", "forgotten: memory and voiceprint")]


def test_admin_forget_and_dob_unlock_write_chain_outcome_rows_without_secrets(tmp_path, mem):
    e, chain = chained(tmp_path, mem)
    c = TestClient(as_peer(e.app, CALLSTATE, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    mem.down = 2
    c.post("/admin/customers/C1001/forget", headers=STAFF)
    c.post("/admin/customers/C1001/forget", headers=STAFF)
    c.post("/admin/customers/C1001/dob_unlock", headers=STAFF)  # not locked: refused
    with e.app.state.store.tx():
        e.app.state.bank.execute("UPDATE customers SET dob_locked_at=1 WHERE id='C1001'")
    c.post("/admin/customers/C1001/dob_unlock", headers=STAFF)
    c.post("/admin/customers/C1001/pin_unlock", headers=STAFF)  # not locked: refused
    with e.app.state.store.tx():
        e.app.state.bank.execute("UPDATE customers SET failures=3, pin_failure_at=? WHERE id='C1001'", (time.time(),))
    c.post("/admin/customers/C1001/pin_unlock", headers=STAFF)
    for act in ("forget", "dob_unlock", "pin_unlock"):  # an id no customer has
        c.post(f"/admin/customers/C9999/{act}", headers=STAFF)
    rows = lambda a: [(r["decision"], r["reason"], r["customer"], r["subject"]["identity"]) for r in chain_rows(chain, kind="outcome", action=a)]
    # the chain's customer field holds only a whole id, so a typed id is not written there at all
    assert rows("staff.customer_forget") == [("error", "partial: memory", None, "retention"), ("ok", "", None, "retention"), ("ok", "", None, "retention")]
    assert rows("staff.dob_unlock") == [("error", "was not locked", None, "retention"), ("ok", "", None, "retention"), ("error", "was not locked", None, "retention")]
    assert rows("staff.pin_unlock") == [("error", "was not locked", None, "retention"), ("ok", "", None, "retention"), ("error", "was not locked", None, "retention")]
    staff_chain = json.dumps([r for r in all_rows(chain) if r.get("action", "").startswith("staff.")])
    staff_legacy = json.dumps([r for r in audit(e) if r["call_id"] is None])
    assert "staff.pin_unlock" in staff_chain and "pin_unlock" in staff_legacy
    for typed in ("C1001", "C9999"):  # no typed id beyond its tail, in either log
        assert typed not in staff_chain and typed not in staff_legacy, typed
    assert "C9999" not in "".join(f.read_text() for f in chain.log_dir.glob("audit-*.jsonl")) + e.audit_path.read_text()
    unknown = [r for r in audit(e) if r["call_id"] is None and r.get("customer_class") == "unknown"]
    assert [(r["action"], r["customer_id"]) for r in unknown] == [("forget_me", None), ("dob_unlock", None), ("pin_unlock", None)]
    TestClient(as_peer(e.app, CALLSTATE, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN}).get("/staff/customers/C1001/locks", headers=STAFF)
    text = short_secret_text(all_rows(chain))
    for secret in ("4821", "1111", DEMO_DOBS["C1001"].isoformat()):  # the keypad PIN, card digits and date of birth
        assert secret not in text, secret
    assert STAFF["X-Staff-Token"] not in "".join(f.read_text() for f in chain.log_dir.glob("audit-*.jsonl"))


def test_unlock_of_a_customer_who_is_not_locked_changes_nothing(env_strong):
    bank = env_strong.app.state.bank
    with env_strong.app.state.store.tx():
        bank.execute("INSERT INTO dob_failure_log VALUES('C1001','x',?)", (time.time(),))
    c = TestClient(as_peer(env_strong.app, CALLSTATE, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post("/admin/customers/C1001/dob_unlock", headers=STAFF).json() == {"unlocked": False}
    assert bank.execute("SELECT COUNT(*) FROM dob_failure_log WHERE customer_id='C1001'").fetchone()[0] == 1


# The demo stack's store: a real sealed file in a 0700 folder, its key in a separate 0700 folder (compose.demo.yaml mounts the
# store writable and the key read-only), loaded by call-state's own start path (VOICEPRINT_SEED, VOICEPRINT_KEY_FILE).
@pytest.fixture
def sealed(tmp_path, monkeypatch):
    store, keys = tmp_path / "voiceprint", tmp_path / "voiceprint-key"
    store.mkdir(mode=0o700)
    keys.mkdir(mode=0o700)
    key = keys / "key"
    key.write_bytes(bytes(range(32)))
    key.chmod(0o600)
    path = store / "voiceprints.sealed"
    VoicePrints(path=path, key=bytes(range(32))).enrol("C1001", [unit(0), unit(0)])
    monkeypatch.setenv("VOICEPRINT_SEED", str(path))
    monkeypatch.setenv("VOICEPRINT_KEY_FILE", str(key))
    return path, key


def seeded_env(tmp_path, mem):  # consent=False: the seeded start grants it, as on the stack
    return make_env(tmp_path, voiceprints=None, memory_delete=mem, consent=False)


def console(e):
    return TestClient(as_peer(e.app, CALLSTATE, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN})


def test_console_erasure_against_a_writable_sealed_store_completes(tmp_path, mem, sealed):
    path, key = sealed
    key_before = key.read_bytes()
    e = seeded_env(tmp_path, mem)
    assert voice(second_call(e), "C1001", unit(0)).json() == {"verified": True}  # enrolled, consented at start
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    assert not VoicePrints.load(path, key).has("C1001")  # gone from the file, not only from memory
    assert path.stat().st_mode & 0o777 == 0o600 and key.read_bytes() == key_before
    assert sorted(p.name for p in path.parent.iterdir()) == [".vp.lock", "voiceprints.sealed"]  # no temp file left behind
    assert (path.parent / ".vp.lock").stat().st_mode & 0o777 == 0o600
    assert voice(second_call(e), "C1001", unit(0)).json()["verified"] is False
    assert console(e).get("/staff/customers/C1001/voice", headers=STAFF).json() == {"enrolled": False, "consent": False}
    assert [r["reason"] for r in audit(e) if r["action"] == "forget_me"] == ["forgotten: memory and voiceprint"]


def test_in_call_forget_against_a_writable_sealed_store_answers_200(tmp_path, mem, sealed):
    path, key = sealed
    e = seeded_env(tmp_path, mem)
    assert keypad(e).status_code == 200
    r = said_forget(e)
    assert (r.status_code, r.json()) == (200, {"done": True})
    assert not VoicePrints.load(path, key).has("C1001") and path.stat().st_mode & 0o777 == 0o600


def test_a_read_only_store_folder_is_why_the_demo_erasure_ended_partial(tmp_path, mem, sealed):
    path, _ = sealed
    before = path.read_bytes()
    e = seeded_env(tmp_path, mem)
    path.parent.chmod(0o500)  # what the old `:ro` mount gave call-state
    try:
        assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": False, "remaining": ["voiceprint"]}
    finally:
        path.parent.chmod(0o700)
    assert path.read_bytes() == before  # a failed rewrite leaves the store whole; a retry finishes
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}


def test_re_enrol_after_erasure_matches_again_after_a_restart(tmp_path, mem, sealed):
    path, key = sealed
    e = seeded_env(tmp_path, mem)
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    store = VoicePrints.load(path, key)  # what `demo_voice_enrol.sh reenrol` runs: load, then enrol into the same file
    store.enrol("C1001", [unit(0)])
    assert path.stat().st_mode & 0o777 == 0o600
    restarted = seeded_env(tmp_path, mem)  # the reseed recreates call-state: same state db, the store read at start
    assert voice(restarted, "C1001", unit(0)).json() == {"verified": True}


@pytest.mark.parametrize("damage", ["corrupt", "no key", "wrong key", "loose mode"])
def test_a_bad_store_or_key_fails_closed_with_a_secret_free_error(tmp_path, mem, sealed, caplog, damage):
    path, key = sealed
    secret = key.read_bytes()
    if damage == "corrupt":
        path.write_bytes(b"\x00not sealed")
    elif damage == "no key":
        key.unlink()
    elif damage == "wrong key":
        key.write_bytes(bytes(32))
    else:
        path.chmod(0o644)
    before = path.read_bytes()
    with caplog.at_level("ERROR", logger="synapse.callstate"):
        e = seeded_env(tmp_path, mem)
    refused = [r.getMessage() for r in caplog.records if "voiceprint seed refused" in r.getMessage()]
    assert len(refused) == 1 and re.fullmatch(r"voiceprint seed refused: [A-Za-z]+; nobody matches and an erasure ends partial until it opens", refused[0]), refused  # the type name only
    assert secret.hex() not in caplog.text and str(path) not in refused[0]
    assert voice(e, "C1001", unit(0)).json()["verified"] is False  # nobody enrolled
    r = console(e).post("/admin/customers/C1001/forget", headers=STAFF).json()
    assert r == {"done": False, "remaining": ["voiceprint"]}  # the file may hold the id: never "done" for a store that does not open
    assert path.read_bytes() == before  # an unloaded store is never rewritten


def test_verify_during_a_forget_is_safe(sealed):
    import threading
    path, key = sealed
    store = VoicePrints.load(path, key)
    seen, errors, stop = set(), [], threading.Event()

    def verify():
        while not stop.is_set():
            try:
                s = store.score("C1001", unit(0))
                seen.add(None if s is None else round(s, 6))
            except Exception as ex:  # any error here is the bug
                errors.append(ex)
    t = threading.Thread(target=verify)
    t.start()
    try:
        time.sleep(0.01)
        assert store.delete("C1001")
        time.sleep(0.01)
    finally:
        stop.set()
        t.join()
    assert errors == [] and seen <= {1.0, None} and store.score("C1001", unit(0)) is None
    assert not VoicePrints.load(path, key).has("C1001")


def test_empty_store_and_key_folders_start_call_state_with_nobody_enrolled(tmp_path, mem, monkeypatch, caplog):
    for d in ("voiceprint", "voiceprint-key"):  # what scripts/stack.sh makes on a fresh machine
        (tmp_path / d).mkdir(mode=0o700)
    monkeypatch.setenv("VOICEPRINT_SEED", str(tmp_path / "voiceprint" / "voiceprints.sealed"))
    monkeypatch.setenv("VOICEPRINT_KEY_FILE", str(tmp_path / "voiceprint-key" / "key"))
    e = seeded_env(tmp_path, mem)
    assert "voiceprint seed refused" not in caplog.text  # an absent store is "nobody enrolled", not an error
    assert voice(e, "C1001", unit(0)).json()["verified"] is False
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    assert [p.name for p in (tmp_path / "voiceprint").iterdir()] == [".vp.lock"]  # a forget never creates a store, only its lock file


def test_concurrent_console_erasures_of_one_customer_all_end_done(tmp_path, mem, sealed):
    import threading
    path, key = sealed
    e = seeded_env(tmp_path, mem)
    start, out = threading.Barrier(4), []

    def erase():
        c = console(e)
        start.wait()
        out.append(c.post("/admin/customers/C1001/forget", headers=STAFF).json())
    ts = [threading.Thread(target=erase) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert out == [{"done": True}] * 4  # none reports a false "partial: voiceprint"
    assert not VoicePrints.load(path, key).has("C1001")


def test_the_erasure_holds_the_call_lock_while_it_deletes_the_template_and_consent(tmp_path, mem, sealed, monkeypatch):
    e = seeded_env(tmp_path, mem)
    held = []
    real = VoicePrints.delete

    def spy(self, cid):
        held.append(e.app.state.lock._is_owned())  # an enrol (inside mutate) cannot interleave
        return real(self, cid)
    monkeypatch.setattr(VoicePrints, "delete", spy)
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    assert held == [True]


def test_an_erasure_after_an_out_of_process_re_enrol_removes_it_from_the_file(tmp_path, mem, sealed):
    path, key = sealed
    e = seeded_env(tmp_path, mem)
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    VoicePrints.load(path, key).enrol("C1001", [unit(0)])  # `reenrol` in its own container; call-state not recreated
    r = console(e).post("/admin/customers/C1001/forget", headers=STAFF).json()
    assert r == {"done": True} and not VoicePrints.load(path, key).has("C1001")
    assert [x["reason"] for x in audit(e) if x["action"] == "forget_me"][-1] == "forgotten: voiceprint"  # it found the file's copy


def test_a_store_written_after_call_state_started_without_one_is_erased_from_the_file(tmp_path, mem, monkeypatch):
    """call-state started on empty folders; the enrol script then made the key and the store. A forget must act on the file."""
    store, keys = tmp_path / "voiceprint", tmp_path / "voiceprint-key"
    store.mkdir(mode=0o700)
    keys.mkdir(mode=0o700)
    path, key = store / "voiceprints.sealed", keys / "key"
    monkeypatch.setenv("VOICEPRINT_SEED", str(path))
    monkeypatch.setenv("VOICEPRINT_KEY_FILE", str(key))
    e = seeded_env(tmp_path, mem)
    key.write_bytes(bytes(range(32)))
    key.chmod(0o600)
    VoicePrints(path=path, key=bytes(range(32))).enrol("C1001", [unit(0)])  # what `enrol` runs in its own container
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    assert not VoicePrints.load(path, key).has("C1001")
    assert [x["reason"] for x in audit(e) if x["action"] == "forget_me"] == ["forgotten: memory and voiceprint"]


def test_a_store_lock_held_elsewhere_ends_the_erasure_partial_without_hanging(tmp_path, mem, sealed, monkeypatch, clock_bound):
    import fcntl
    import os
    path, key = sealed
    e = seeded_env(tmp_path, mem)
    monkeypatch.setattr(VoicePrints, "_LOCK_WAIT", 0.3)
    fd = os.open(path.parent / ".vp.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)  # a hung writer in another container
    try:
        t0 = time.monotonic()
        r = console(e).post("/admin/customers/C1001/forget", headers=STAFF).json()
        assert r == {"done": False, "remaining": ["voiceprint"]}
        assert not clock_bound or time.monotonic() - t0 < 5
    finally:
        os.close(fd)
    assert VoicePrints.load(path, key).has("C1001")
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}  # the retry finishes


def test_forget_clears_the_call_summary_and_fences_later_writes(env_strong):
    """A summary the worker was writing when the caller asked to be forgotten must not land after the forget."""
    e = env_strong
    put = lambda: e.c.put(f"/calls/{e.id}/summary", json={"text": "The caller asked to delete their data."}, headers=e.auth)  # noqa: E731
    assert put().status_code == 204 and record(e)["summary"]
    assert said_forget(e).json() == {"done": True}
    assert record(e)["summary"] == ""
    assert put().status_code == 409 and record(e)["summary"] == ""


def reopen(e, tmp_path, mem):
    """The same state file in a new call-state: a restart."""
    from test_voice_callstate import NoDispatch
    from synapse.callstate.app import create_app
    app = create_app(dispatcher=NoDispatch(), audit_path=str(tmp_path / "a.jsonl"), voiceprints=VoicePrints({}),
                     state_db=str(tmp_path / "a.db"), memory_delete=mem)
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def test_the_forget_fence_on_the_summary_survives_a_call_state_restart(env_strong, tmp_path, mem):
    e = env_strong
    assert said_forget(e).json() == {"done": True}
    c = reopen(e, tmp_path, mem)
    assert c.put(f"/calls/{e.id}/summary", json={"text": "The caller asked to delete their data."}, headers=e.auth).status_code == 409
    assert c.get(f"/calls/{e.id}/record", headers=e.auth).json()["summary"] == ""


def test_a_staff_forget_clears_the_summary_of_a_live_call_and_fences_later_writes(env_strong, tmp_path, mem):
    e = env_strong
    put = lambda c=e.c: c.put(f"/calls/{e.id}/summary", json={"text": "The caller lost a card in Paris."}, headers=e.auth)  # noqa: E731
    assert put().status_code == 204 and record(e)["summary"]
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    assert record(e)["summary"] == ""
    assert put().status_code == 409 and record(e)["summary"] == ""
    assert put(reopen(e, tmp_path, mem)).status_code == 409  # durable


def test_a_staff_forget_answers_and_audits_the_same_with_or_without_a_live_call(tmp_path, mem):
    """No oracle: whether the customer is on a call now changes neither the answer nor the audit row."""
    rows = []
    for name, live in (("x", True), ("y", False)):
        (tmp_path / name).mkdir()
        m = Memory(tmp_path / name)  # its own store each time: a forget fences the customer's saves for an hour, so a second save would hold nothing
        assert save(m.c, "a", SAVED).status_code == 200  # something to forget each time
        e = make_env(tmp_path, memory_delete=m, name=name)
        if live:
            assert keypad(e).status_code == 200
        n = len(audit(e))
        assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
        assert all(is_ref(r["customer_id"]) for r in audit(e)[n:])  # two banks: two random refs, compared by shape
        rows.append([{k: v for k, v in r.items() if k not in ("at", "ts", "time", "seq", "prev", "hash", "customer_id")} for r in audit(e)[n:]])
    assert rows[0] == rows[1]


@pytest.mark.parametrize("path", ["/staff/customers/C1001/locks", "/staff/customers/C1001/voice", "/staff/voice/summary"])
def test_a_staff_read_during_another_route_s_write_never_errors(tmp_path, mem, sealed, path):
    """The staff reads share call-state's SQLite connection with every write: each must take the call lock, as the
    erasure's customer read does, or a write on the connection at the same moment raises InterfaceError."""
    import threading
    e = seeded_env(tmp_path, mem)
    want = console(e).get(path, headers=STAFF).json()
    app, stop, errors = e.app, threading.Event(), []

    def write():  # what any mutating route does: a transaction on the shared connection under the call lock
        while not stop.is_set():
            with app.state.lock, app.state.store.tx():
                app.state.bank.execute("UPDATE customers SET failures=failures WHERE id='C1001'")

    def read():
        c = console(e)
        for _ in range(150):
            try:
                if (r := c.get(path, headers=STAFF)).status_code != 200 or r.json() != want:
                    errors.append(r.status_code)
            except Exception as x:  # noqa: BLE001
                errors.append(type(x).__name__)
    w = threading.Thread(target=write)
    w.start()
    rs = [threading.Thread(target=read) for _ in range(4)]
    [t.start() for t in rs]
    [t.join() for t in rs]
    stop.set()
    w.join()
    assert errors == []


@pytest.mark.sqlite_only("a byte scan of the SQLite file: the Postgres erasure contract is erasure-contract-note.md")
def test_a_forget_on_a_live_call_clears_the_recall_and_leaves_no_text_in_state_db(env_strong, tmp_path):
    """record.recall follows the summary's fence, and its bytes leave state.db with the forget."""
    e = env_strong
    canary = "zanzibarquokka"
    put = lambda: e.c.put(f"/calls/{e.id}/recall", json={"items": [f"Fact: Has a dog called {canary}"]}, headers=e.auth)  # noqa: E731
    assert put().status_code == 204 and record(e)["recall"]
    dbs = [p for p in tmp_path.rglob("*.db") if canary.encode() in p.read_bytes()]
    assert dbs  # present before: a clean scan after means something
    assert said_forget(e).json() == {"done": True}
    assert record(e)["recall"] == [] and put().status_code == 409
    assert [p for p in dbs if canary.encode() in p.read_bytes()] == []


def test_a_staff_forget_clears_the_recall_of_a_live_call(env_strong, tmp_path, mem):
    e = env_strong
    put = lambda c=e.c: c.put(f"/calls/{e.id}/recall", json={"items": ["Fact: Prefers email"]}, headers=e.auth)  # noqa: E731
    assert put().status_code == 204 and record(e)["recall"]
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    assert record(e)["recall"] == [] and put().status_code == 409


@pytest.mark.sqlite_only("a byte scan of the SQLite file: the Postgres erasure contract is erasure-contract-note.md")
def test_a_forget_erases_the_customers_call_tries_from_every_file(tmp_path, mem):
    """call_tries names a customer a call typed and missed: the forget takes those rows, another customer's stay.
    The customer row and the call's own customer_id remain by design, so the canary is the stored (call id, customer id) pair."""
    e = make_env(tmp_path, memory_delete=mem)
    for cid in ("C1001", "C1002"):
        assert keypad(e, cid=cid, pin="0000").status_code == 401
    tries = lambda: e.app.state.bank.execute("SELECT customer_id FROM call_tries ORDER BY customer_id").fetchall()  # noqa: E731
    assert tries() == [("C1001",), ("C1002",)]
    canary = (e.id + "C1001").encode()  # a row's text values sit back to back in the table and in its key index
    assert any(canary in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())  # present before: a clean scan means something
    assert console(e).post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    assert tries() == [("C1002",)]
    assert [p for p in tmp_path.rglob("*") if p.is_file() and canary in p.read_bytes()] == []
