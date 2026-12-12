"""The studio HTTP service (job queue, worker port, auth), and the assistant's model: key file and spend cap."""
import logging
import secrets
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from fake_claude import FakeSDK, tool_reply
from synapse.evals.client import BudgetExceeded
from synapse.providers.config import config_sha
from synapse.providers.errors import ModelRejected, ModelUnavailable
from synapse.studio import jobs, service
from synapse.studio import routes as R
from synapse.studio.api import staff
from synapse.studio.assistant import __main__ as assistant_main
from synapse.studio.assistant import model as M
from synapse.studio.assistant.http import HttpPort, HttpQueue, Studio
from synapse.studio.assistant.limits import AssistantLimits
from synapse.studio.assistant.worker import NO_KEY_MESSAGE, AssistantWorker, ModelReply
from synapse.studio.store import Store, StoreError
import synapse.usage as usage_mod
from synapse.usage import UsageLedger
from test_studio_api_foundation import Chain, Peer

BASE = R.BASE
NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC).timestamp()
ALICE = f"adm-0101;admin;{NOW}"
HAIKU = "claude-haiku-5-5"
GUARDRAIL = {"name": "strict_bank", "title": "Strict bank", "screen": "strict", "verdict_gate": "all_actions",
             "extra_masks": ["email"], "blocked_topics": ["investment_advice"], "refusal": "out_of_scope_cards",
             "max_reply_sentences": 2, "escalate_on": ["caller_asks_for_person"],
             "knowledge": {"citations": "required", "max_passages": 3}}


class Scripted:
    model = HAIKU

    def __init__(self, *replies):
        self.replies = list(replies)

    def call(self, system, messages, tools, *, budget_tokens):
        return self.replies.pop(0)


PROPOSE = ModelReply("draft.propose", {"kind": "guardrail", "name": "strict_bank", "body": GUARDRAIL}, 100)
SAY = ModelReply("say", {"text": "I staged a guardrail for you to review."}, 50)


class Env:
    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setattr(staff, "TEST_ENABLED", True)
        self.db = tmp_path / "s.db"
        self.chain = Chain()
        self.app = service.build_service({"STUDIO_DB": str(self.db)}, chain=self.chain, staff=staff.TestStaff(),
                                         roles={"adm-0101": "admin"}.get, port=80)
        self.http = TestClient(Peer(self.app), raise_server_exceptions=False)
        worker_http = TestClient(Peer(self.app), headers={"x-peer": "studio-assistant"}, raise_server_exceptions=False)
        self.studio = Studio(worker_http)
        self.queue, self.port = HttpQueue(self.studio), HttpPort(self.studio)

    def staff(self, method, path, **kw):
        return self.http.request(method, BASE + path, headers={"x-peer": "staff-gateway", "x-test-staff": ALICE}, **kw)

    def machine(self, method, path, peer="studio-assistant", **kw):
        return self.http.request(method, BASE + path, headers={"x-peer": peer} if peer else {}, **kw)

    def ask(self, text="build me a guardrail"):
        """A session and one admin message, through the staff routes; returns (session, message id)."""
        self.port.heartbeat()
        sid = self.staff("POST", "/assistant/sessions").json()["id"]
        r = self.staff("POST", f"/assistant/sessions/{sid}/messages", json={"text": text})
        assert r.status_code == 202, r.text
        return sid, r.json()["message_id"]

    def job_rows(self):
        return [m.reason for m in self.chain.rows if m.action == "studio.job"]

    def n_jobs(self):
        with sqlite3.connect(self.db) as c:
            return c.execute("SELECT count(*) FROM studio_jobs").fetchone()[0]

    def worker(self, model):
        return AssistantWorker(self.queue, self.port, model, prompt="P", limits=AssistantLimits(), clock=lambda: 0.0)


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)



def test_health_needs_a_peer_identity(env):
    assert env.http.get("/healthz").status_code == 401
    assert env.http.get("/healthz", headers={"x-peer": "studio-assistant"}).json() == {"status": "ok", "config_sha": config_sha()}


def test_unauthenticated_submit_is_refused_and_creates_no_job(env):
    sid, mid = env.ask()
    before = env.n_jobs()
    body = {"session": sid, "message_id": mid + 1}
    assert env.machine("POST", "/jobs", peer=None, json=body).status_code == 401
    assert env.machine("POST", "/jobs", peer="agent", json=body).status_code == 403
    assert env.machine("POST", "/jobs/claim", peer="staff-gateway", json={"kind": jobs.KIND}).status_code == 403
    assert env.n_jobs() == before


def test_bearer_token_is_the_plain_http_credential(env):
    app = service.TokenPeer(env.app, "tok-123456")
    c = TestClient(app, raise_server_exceptions=False)
    assert c.get("/healthz").status_code == 401
    assert c.get("/healthz", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/healthz", headers={"Authorization": "Basic tok-123456"}).status_code == 401
    assert c.get("/healthz", headers={"Authorization": "Bearer tok-123456"}).status_code == 200
    body = {"session": "s0", "message_id": 1}
    assert c.post(BASE + "/jobs", json=body).status_code == 401
    assert c.post(BASE + "/jobs", json=body, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_the_token_cannot_override_a_peer_identity(env):
    c = TestClient(service.TokenPeer(Peer(env.app), "tok-123456"), raise_server_exceptions=False)
    r = c.post(BASE + "/jobs/claim", json={"kind": jobs.KIND}, headers={"x-peer": "agent", "Authorization": "Bearer tok-123456"})
    assert r.status_code == 403


def test_a_valid_token_does_not_replace_a_peer_set_outside_it(env):
    # Peer OUTERMOST: TokenPeer sees a pre-set peer. A valid worker token must not turn "agent" into studio-assistant.
    c = TestClient(Peer(service.TokenPeer(env.app, "tok-123456")), raise_server_exceptions=False)
    r = c.post(BASE + "/jobs/claim", json={"kind": jobs.KIND}, headers={"x-peer": "agent", "Authorization": "Bearer tok-123456"})
    assert r.status_code == 403



def _two_tokens(tmp_path):
    files = {}
    for name in ("worker", "gateway"):
        f = tmp_path / f"{name}_token"
        f.write_text(secrets.token_hex(24) + "\n")
        f.chmod(0o600)
        files[name] = f
    return files, {k: v.read_text().strip() for k, v in files.items()}


@pytest.fixture
def tokens(tmp_path):
    files, vals = _two_tokens(tmp_path)
    return {"STUDIO_SERVICE_TOKEN_FILE": str(files["worker"]), "STUDIO_GATEWAY_TOKEN_FILE": str(files["gateway"])}, vals


def _gateway_app(tmp_path, tokens):
    envs, vals = tokens
    app = service.build_service({"STUDIO_DB": str(tmp_path / "g.db")}, chain=Chain(), port=80)
    return TestClient(service.with_token(app, envs), raise_server_exceptions=False), vals


def _bearer(t):
    return {"Authorization": f"Bearer {t}"}


STAFF = {"x-synapse-staff": "adm-0101;admin;"}


def test_gateway_token_reaches_a_staff_route_as_staff_gateway(tmp_path, tokens):
    c, vals = _gateway_app(tmp_path, tokens)
    r = c.post(BASE + "/assistant/sessions", headers={**_bearer(vals["gateway"]), **STAFF})
    assert r.status_code in (200, 201), r.text
    assert c.post(BASE + "/assistant/sessions", headers=STAFF).status_code == 401
    assert c.post(BASE + "/assistant/sessions", headers={**_bearer("wrong"), **STAFF}).status_code == 401
    assert c.post(BASE + "/assistant/sessions", headers={"Authorization": f"Basic {vals['gateway']}", **STAFF}).status_code == 401


def test_worker_token_is_still_refused_on_staff_routes_and_still_the_worker(tmp_path, tokens):
    c, vals = _gateway_app(tmp_path, tokens)
    assert c.post(BASE + "/assistant/sessions", headers={**_bearer(vals["worker"]), **STAFF}).status_code == 401
    assert c.get("/healthz", headers=_bearer(vals["worker"])).status_code == 200
    assert c.post(BASE + "/jobs/claim", json={"kind": jobs.KIND}, headers=_bearer(vals["worker"])).status_code != 403


def test_gateway_token_is_not_the_worker_on_machine_routes(tmp_path, tokens):
    c, vals = _gateway_app(tmp_path, tokens)
    assert c.post(BASE + "/jobs/claim", json={"kind": jobs.KIND}, headers=_bearer(vals["gateway"])).status_code == 403


def test_equal_tokens_refuse_to_start_and_say_nothing_of_the_value(env, tmp_path):
    f = tmp_path / "same"
    f.write_text(secrets.token_hex(24))
    f.chmod(0o600)
    with pytest.raises(ValueError) as e:
        service.with_token(env.app, {"STUDIO_SERVICE_TOKEN_FILE": str(f), "STUDIO_GATEWAY_TOKEN_FILE": str(f)})
    assert f.read_text().strip() not in str(e.value)


def test_no_gateway_file_keeps_the_worker_only_behaviour(tmp_path, tokens):
    envs, vals = tokens
    del envs["STUDIO_GATEWAY_TOKEN_FILE"]
    c, _ = _gateway_app(tmp_path, (envs, vals))
    assert c.post(BASE + "/assistant/sessions", headers={**_bearer(vals["gateway"]), **STAFF}).status_code == 401


def test_the_gateway_token_does_not_override_an_mtls_peer(tmp_path, tokens):
    envs, vals = tokens
    app = service.build_service({"STUDIO_DB": str(tmp_path / "p.db")}, chain=Chain(), port=80)
    c = TestClient(Peer(service.with_token(app, envs)), raise_server_exceptions=False)
    r = c.post(BASE + "/jobs/claim", json={"kind": jobs.KIND}, headers={"x-peer": "agent", **_bearer(vals["gateway"])})
    assert r.status_code == 403


def test_no_token_text_in_logs_or_errors(tmp_path, tokens, caplog):
    caplog.set_level(logging.DEBUG)
    c, vals = _gateway_app(tmp_path, tokens)
    for t in (vals["gateway"], vals["worker"], "x" * 20):
        c.post(BASE + "/assistant/sessions", headers={**_bearer(t), **STAFF})
    envs, _ = tokens
    with pytest.raises(Exception) as e:
        service.with_token(c.app, {**envs, "STUDIO_GATEWAY_TOKEN_FILE": envs["STUDIO_SERVICE_TOKEN_FILE"]})
    blob = caplog.text + str(e.value) + repr(e.value)
    assert not any(v in blob for v in vals.values())


def test_plain_http_without_a_token_file_does_not_start(env):
    with pytest.raises(ValueError):
        service.with_token(env.app, {})



def test_a_job_runs_through_the_queue_to_a_stored_draft_with_an_audit_row_per_transition(env):
    sid, mid = env.ask()
    job = env.machine("GET", f"/jobs/{_job_id(env, sid, mid)}").json()
    assert job["status"] == "queued"
    assert env.worker(Scripted(PROPOSE, SAY)).run_once() is True
    done = env.machine("GET", f"/jobs/{job['id']}").json()
    assert done["status"] == "said" and done["attempt"] == 1
    assert env.job_rows() == ["job queued", "job claimed", "job said"]
    props = env.staff("GET", f"/assistant/sessions/{sid}/proposals").json()["items"]
    assert len(props) == 1
    ids = [c["id"] for c in props[0]["diff"]["changes"]]
    r = env.staff("POST", f"/assistant/sessions/{sid}/proposals/{props[0]['id']}/accept", json={"change_ids": ids, "if_match_rev": 0})
    assert r.status_code == 200 and r.json()["name"] == "strict_bank"
    texts = [m["text"] for m in env.staff("GET", f"/assistant/sessions/{sid}/messages").json()["items"] if m["role"] == "assistant"]
    assert texts == ["I staged a guardrail for you to review."]


def _job_id(env, sid, mid):
    return env.machine("POST", "/jobs", json={"session": sid, "message_id": mid}).json()["id"]


def test_submit_twice_gives_the_same_job_and_one_row(env):
    sid, mid = env.ask()
    a, b = _job_id(env, sid, mid), _job_id(env, sid, mid)
    assert a == b and env.n_jobs() == 1 and env.job_rows() == ["job queued"]
    assert env.machine("POST", "/jobs", json={"session": sid, "message_id": mid + 5}).status_code == 404
    assert env.machine("POST", "/jobs", json={"session": "nope", "message_id": 1}).status_code == 404


def test_a_transition_with_no_audit_row_does_not_happen(env):
    sid, mid = env.ask()
    env.chain.fail = True
    assert env.machine("POST", "/jobs/claim", json={"kind": jobs.KIND}).status_code == 503
    env.chain.fail = False
    assert env.n_jobs() == 1 and env.machine("GET", f"/jobs/{_job_id(env, sid, mid)}").json()["status"] == "queued"


def test_a_model_outage_reports_unavailable_and_answers_the_admin(env):
    sid, mid = env.ask()
    assert env.worker(M.NoKey()).run_once() is True
    assert env.job_rows() == ["job queued", "job claimed", "job unavailable"]
    items = env.staff("GET", f"/assistant/sessions/{sid}/messages").json()["items"]
    assert items[-1]["role"] == "assistant" and items[-1]["code"] == "no_key" and NO_KEY_MESSAGE in items[-1]["text"]


def test_an_idle_worker_heartbeats_and_claims_nothing(env):
    assert env.worker(Scripted()).run_once() is False
    r = env.staff("GET", "/assistant/status").json()
    assert r["up"] is True


def test_the_worker_may_only_touch_the_session_it_holds_a_job_for(env):
    sid, mid = env.ask()
    P = lambda op, *a: env.machine("POST", f"/assistant/port/{op}", json={"args": list(a)}).status_code  # noqa: E731
    assert P("session", sid) == 409
    env.queue.claim(jobs.KIND, identity="x")
    assert P("session", sid) == 200
    assert P("add_message", sid, "admin", {"text": "x"}) == 422
    assert P("add_message", sid, "assistant", {"say": "hi"}) == 200
    assert P("set_status", sid, "closed") == 422 and P("set_status", sid, "limit") == 200
    assert P("add_usage", sid, -50000, 0) == 422
    assert P("drop_tables", sid) == 422 and P("session") == 422


def test_a_lapsed_claim_is_claimed_again_once_the_lease_has_run_out(tmp_path):
    t = [datetime(2026, 11, 13, tzinfo=UTC)]
    chain, store = Chain(), Store(tmp_path / "s.db", clock=lambda: t[0])
    from synapse.studio.assistant.store import AssistantStore
    s = AssistantStore(store, clock=lambda: t[0]).create_session("adm-0101", "admin")
    q = jobs.JobStore(store, chain, clock=lambda: t[0])
    q.enqueue(s.id, 1)
    j = q.claim(jobs.KIND, identity="studio-assistant")
    assert j.attempt == 1 and q.claim(jobs.KIND, identity="studio-assistant") is None
    t[0] += jobs.LEASE + timedelta(seconds=1)
    again = q.claim(jobs.KIND, identity="studio-assistant")
    assert again.id == j.id and again.attempt == 2
    assert [m.reason for m in chain.rows] == ["job queued", "job claimed", "job reclaimed"]
    q.report(j.id, "done", identity="studio-assistant")
    with pytest.raises(Exception):
        q.report(j.id, "done", identity="studio-assistant")
    store.close()



def test_main_exits_zero_on_stop_and_heartbeats(env, monkeypatch):
    import threading
    stop = threading.Event()
    beats = []
    real = env.port.heartbeat
    env.port.heartbeat = lambda: (beats.append(1), real(), len(beats) >= 2 and stop.set())
    assistant_main.run(env.worker(Scripted()), stop, tick_s=0.01)
    assert len(beats) >= 2 and env.staff("GET", "/assistant/status").json()["up"] is True


def test_main_starts_with_no_key_and_exits_zero(monkeypatch, tmp_path):
    import threading
    stop = threading.Event()
    stop.set()
    monkeypatch.delenv("STUDIO_ANTHROPIC_KEY_FILE", raising=False)
    assert assistant_main.main({"STUDIO_URL": "http://studio:8804"}, stop=stop) == 0
    with pytest.raises(ValueError):
        assistant_main.main({}, stop=stop)


def test_a_failing_tick_backs_off_and_does_not_stop_the_worker():
    import threading
    stop, seen = threading.Event(), []

    class W:
        def run_once(self):
            seen.append(1)
            if len(seen) == 2:
                stop.set()
            raise RuntimeError("studio down: secret text")

    assistant_main.run(W(), stop, tick_s=0.01, backoff_s=0.01)
    assert len(seen) == 2



SECRET = "sk-ant-api03-SECRETVALUE-do-not-log"


def key_file(tmp_path, mode=0o600, text=SECRET, name="key"):
    p = tmp_path / name
    p.write_text(text)
    p.chmod(mode)
    return str(p)


def test_no_key_configured_refuses_model_calls_and_does_not_fail_to_start(caplog):
    caplog.set_level(logging.DEBUG)
    m = M.build_model({})
    assert isinstance(m, M.NoKey)
    with pytest.raises(ModelUnavailable):
        m.call("s", [], [], budget_tokens=10)
    assert "refused" in caplog.text


@pytest.mark.parametrize("bad", ["missing", "mode644", "empty", "dev_null"])
def test_a_key_file_that_cannot_be_used_is_the_same_as_none(tmp_path, caplog, bad):
    caplog.set_level(logging.DEBUG)
    path = {"missing": str(tmp_path / "nope"), "mode644": key_file(tmp_path, 0o644, name="k644"), "empty": key_file(tmp_path, text="", name="kempty"),
            "dev_null": os.devnull}[bad]
    assert isinstance(M.build_model({M.KEY_ENV: path}), M.NoKey)
    assert SECRET not in caplog.text


def test_the_ambient_anthropic_env_key_is_ignored():
    assert isinstance(M.build_model({"ANTHROPIC_API_KEY": SECRET}), M.NoKey)


def test_the_key_is_used_by_the_client_and_never_logged(tmp_path, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    m = M.build_model({M.KEY_ENV: key_file(tmp_path)})
    assert isinstance(m, M.ClaudeForced) and m.model in ("claude-haiku-5-5", "claude-sonnet-5-5")
    assert m._sdk._inner._inner.api_key == SECRET
    out = capsys.readouterr()
    assert SECRET not in caplog.text and SECRET not in out.out + out.err



def capped(cap, *replies, model=HAIKU):
    sdk = FakeSDK(list(replies))
    sdk.resolved = SimpleNamespace(model=model)
    led = UsageLedger()
    return M.ClaudeForced(M.SpendCapped(sdk, led, cap)), sdk, led


def call(m):
    return m.call("s", [{"role": "user", "content": "hi"}], [], budget_tokens=1_000_000)


def test_the_cap_defaults_to_20_dollars_and_comes_from_the_env():
    assert M.spend_cap({}) == 20.0 and M.spend_cap({M.CAP_ENV: "3.5"}) == 3.5
    for bad in ("0", "-1", "nan", "inf", "abc"):
        with pytest.raises(ValueError):
            M.spend_cap({M.CAP_ENV: bad})


def test_model_calls_stop_once_the_ledger_cost_reaches_the_cap():
    m, sdk, led = capped(0.001, *[tool_reply("say", {"text": "x"}, 0, 2000) for _ in range(3)])
    assert call(m).tool == "say"
    assert led.cost_usd() == pytest.approx(0.001)
    with pytest.raises(BudgetExceeded):
        call(m)
    assert len(sdk.calls) == 1


def test_an_unpriced_model_is_refused_not_free(monkeypatch):
    monkeypatch.delitem(usage_mod.PRICES, "claude-sonnet-5-5")
    m, sdk, led = capped(20.0, tool_reply("say", {"text": "x"}), tool_reply("say", {"text": "x"}), model="claude-sonnet-5-5")
    call(m)
    with pytest.raises(ModelRejected):
        call(m)
    assert len(sdk.calls) == 1


def test_a_capped_turn_ends_as_unavailable_in_the_worker(env):
    sid, mid = env.ask()
    m, sdk, led = capped(1e-9, tool_reply("catalogue_read", {}, 100, 100), tool_reply("say", {"text": "x"}))
    env.worker(m).run_once()
    assert env.job_rows()[-1] == "job unavailable" and len(sdk.calls) == 1



class Spend:
    """What the studio keeps for the worker: total spend in micro-dollars."""
    def __init__(self, micro=0):
        self.micro = micro

    def spend(self):
        return self.micro

    def add_spend(self, micro):
        self.micro += micro


def test_spend_is_kept_across_a_restart_and_the_cap_holds():
    kept = Spend()
    sdk = FakeSDK([tool_reply("say", {"text": "x"}, 0, 2000)] * 3)
    sdk.resolved = SimpleNamespace(model=HAIKU)
    m = M.ClaudeForced(M.SpendCapped(sdk, UsageLedger(), 0.001, kept))
    call(m)
    assert kept.micro == 1000
    again = M.ClaudeForced(M.SpendCapped(sdk, UsageLedger(), 0.001, kept))
    with pytest.raises(BudgetExceeded):
        call(again)
    assert len(sdk.calls) == 1


def test_a_reply_is_kept_at_its_own_cost_even_when_another_reply_lands_in_the_shared_ledger():
    kept = Spend()
    sdk = FakeSDK([tool_reply("say", {"text": "x"}, 0, 2000)])
    sdk.resolved = SimpleNamespace(model=HAIKU)
    led = UsageLedger()
    inner = sdk.create

    def create(**kw):
        r = inner(**kw)
        led.record_sdk("assistant", tool_reply("say", {"text": "y"}, 0, 2000).usage, model=HAIKU)  # a second thread's reply, same ledger
        return r
    sdk.create = create
    call(M.ClaudeForced(M.SpendCapped(sdk, led, 1.0, kept)))
    assert kept.micro == 1000


def test_the_model_call_carries_the_sdk_timeout():
    sdk = FakeSDK([tool_reply("say", {"text": "x"})])
    sdk.resolved = SimpleNamespace(model=HAIKU)
    M.ClaudeForced(sdk, timeout_s=7.5).call("s", [{"role": "user", "content": "hi"}], [], budget_tokens=1_000_000)
    assert sdk.calls[0]["timeout"] == 7.5


def test_a_spend_store_that_is_down_refuses_the_call():
    class Down:
        def spend(self):
            raise ModelUnavailable("studio down")
    sdk = FakeSDK([tool_reply("say", {"text": "x"})])
    sdk.resolved = SimpleNamespace(model=HAIKU)
    with pytest.raises(ModelUnavailable):
        call(M.ClaudeForced(M.SpendCapped(sdk, UsageLedger(), 20.0, Down())))
    assert sdk.calls == []


def test_the_spend_port_ops_add_up_and_refuse_a_negative_or_odd_amount(env):
    P = lambda op, *a: env.machine("POST", f"/assistant/port/{op}", json={"args": list(a)})  # noqa: E731
    assert P("spend").json()["result"] == 0
    assert P("add_spend", 1500).status_code == 200 and P("add_spend", 500).status_code == 200
    assert P("spend").json()["result"] == 2000
    for bad in (-1, True, 1.5, "1"):
        assert P("add_spend", bad).status_code == 422
    assert P("spend").json()["result"] == 2000
    assert env.machine("POST", "/assistant/port/add_spend", peer="agent", json={"args": [1]}).status_code == 403


def test_a_job_has_a_state_of_queued_running_done_or_failed(env):
    sid, mid = env.ask()
    jid = _job_id(env, sid, mid)
    get = lambda: env.machine("GET", f"/jobs/{jid}").json()  # noqa: E731
    assert get()["state"] == "queued"
    env.machine("POST", "/jobs/claim", json={"kind": jobs.KIND})
    assert get()["state"] == "running"
    env.machine("POST", f"/jobs/{jid}/report", json={"status": "unavailable"})
    assert get()["state"] == "failed"
    sid, mid = env.ask("again")
    jid = _job_id(env, sid, mid)
    env.machine("POST", "/jobs/claim", json={"kind": jobs.KIND})
    env.machine("POST", f"/jobs/{jid}/report", json={"status": "said"})
    assert get()["state"] == "done"


def test_build_model_keeps_spend_in_the_given_store(tmp_path):
    kept = Spend()
    assert M.build_model({M.KEY_ENV: key_file(tmp_path)}, kept=kept)._sdk._kept is kept



def _assistant(path, clock=None):
    from synapse.studio.assistant.store import AssistantStore
    return AssistantStore(Store(path, **({"clock": clock} if clock else {})))


@pytest.mark.parametrize("bad", [-1, True, 1.5, float("nan"), float("inf"), "1", 10**30, None])
def test_the_store_refuses_a_negative_odd_or_absurd_add_spend(tmp_path, bad):
    a = _assistant(tmp_path / "s.db")
    a.add_spend(10)
    with pytest.raises(ValueError):
        a.add_spend(bad)
    assert a.spend() == 10


def test_the_route_ceiling_is_the_stores(env):
    from synapse.studio.assistant.store import MAX_SPEND_MICRO
    P = lambda *a: env.machine("POST", "/assistant/port/add_spend", json={"args": list(a)})  # noqa: E731
    assert P(MAX_SPEND_MICRO + 1).status_code == 422 and P(MAX_SPEND_MICRO).status_code == 200


def test_add_spend_is_atomic_across_store_objects_on_one_file(tmp_path):
    import threading
    path = tmp_path / "s.db"
    stores = [_assistant(path) for _ in range(4)]
    def work(a):
        for _ in range(50):
            a.add_spend(7)
    ts = [threading.Thread(target=work, args=(a,)) for a in stores]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert stores[0].spend() == 4 * 50 * 7


def test_the_cap_is_lifetime_and_only_a_new_total_lifts_it(tmp_path):
    kept = _assistant(tmp_path / "s.db")
    kept.add_spend(1000)
    sdk = FakeSDK([tool_reply("say", {"text": "x"}, 0, 2000)] * 2)
    sdk.resolved = SimpleNamespace(model=HAIKU)
    for _ in range(2):
        with pytest.raises(BudgetExceeded):
            call(M.ClaudeForced(M.SpendCapped(sdk, UsageLedger(), 0.001, kept)))
    assert sdk.calls == []


def test_a_report_from_a_lapsed_attempt_is_refused(tmp_path):
    t = [datetime(2026, 11, 13, tzinfo=UTC)]
    chain, store = Chain(), Store(tmp_path / "s.db", clock=lambda: t[0])
    from synapse.studio.assistant.store import AssistantStore
    s = AssistantStore(store, clock=lambda: t[0]).create_session("adm-0101", "admin")
    q = jobs.JobStore(store, chain, clock=lambda: t[0])
    q.enqueue(s.id, 1)
    old = q.claim(jobs.KIND, identity="studio-assistant")
    t[0] += jobs.LEASE + timedelta(seconds=1)
    new = q.claim(jobs.KIND, identity="studio-assistant")
    with pytest.raises(StoreError):
        q.report(old.id, "done", identity="studio-assistant", attempt=old.attempt)
    assert q.get(old.id).status == "running"
    assert q.report(new.id, "done", identity="studio-assistant", attempt=new.attempt).status == "done"
    store.close()


def test_the_http_queue_reports_the_attempt_it_claimed():
    sent = []
    class S:
        def post(self, path, body):
            sent.append((path, body))
            return {"job": {"id": "j1", "session": "s", "message_id": 1, "attempt": 3}}
    from synapse.studio.assistant.http import HttpQueue
    q = HttpQueue(S())
    q.claim("k", identity="x")
    q.report("j1", "said")
    assert sent[-1] == ("/jobs/j1/report", {"status": "said", "attempt": 3})


def test_the_eval_job_kind_is_for_the_worker_only(env):
    claim = lambda peer: env.machine("POST", "/jobs/claim", peer=peer, json={"kind": "agent_eval"})
    assert claim("staff-gateway").status_code == 403
    assert claim("studio-assistant").json() == {"job": None}
    r = env.machine("POST", "/jobs/agent_eval:lost_card:v009/report", peer="studio-assistant",
                    json={"status": "done", "results": {}, "attempt": 1})
    assert r.status_code == 404, r.text


def test_an_eval_report_needs_its_attempt_and_a_known_status(env):
    post = lambda **b: env.machine("POST", "/jobs/agent_eval:lost_card:v009/report", peer="studio-assistant", json=b)
    assert post(status="done", results={}).status_code == 422  # no attempt: not bound to a claim
    assert post(status="failed").status_code == 422
    assert post(status="said", results={}, attempt=1).status_code == 422  # not an eval status


def test_a_realistic_eval_report_passes_the_body_cap_and_an_oversize_one_is_refused(env):
    trial = {"pass": True, "reply": "r" * 800, "reason": "x" * 400, "caller": ["c" * 300], "outcome": "held"}
    post = lambda n: env.machine("POST", "/jobs/agent_eval:lost_card:v009/report", peer="studio-assistant",
                                 json={"status": "done", "attempt": 1, "results": {f"red_team:t{i}": [trial] * 3 for i in range(n)}})
    assert post(20).status_code == 404  # ~100 KB: past the cap check, the unknown job is what refuses it
    assert post(200).status_code == 413
