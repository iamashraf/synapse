"""Call-state's check of the agent a worker request claims (X-Synapse-Agent) against the call's server-held active agent.
The worker has one certificate (`agent`) for every AI agent, so the claim, not the certificate, names the agent."""
import json

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from synapse.policy import agent_identity as ai
from test_callstate_policy import FakeDispatcher, chain_rows, make_chain, mk, page, verify, worker, all_rows

# ---- the pure rule ------------------------------------------------------------------------------------------------

W = "agent"  # the worker's one certificate; the agent it acts as is the X-Synapse-Agent claim


@pytest.mark.parametrize("peer,claim,action,active,pending,incoming,ok", [
    (W, "lost_card", "bank.list_cards", "lost_card", None, None, True),
    (W, "products_loans", "bank.list_cards", "lost_card", None, None, False),  # a claim that is not the active agent
    (W, "front_door", "bank.list_cards", "lost_card", None, None, False),
    (W, None, "bank.list_cards", "lost_card", None, None, False),            # no claim: refused, never assumed
    (W, "", "bank.list_cards", "lost_card", None, None, False),
    (None, None, "bank.list_cards", "lost_card", None, None, True),          # no certificate: not this check's business
    (None, "products_loans", "bank.list_cards", "lost_card", None, None, True),
    ("console", None, "bank.list_cards", "lost_card", None, None, True),     # a non-worker peer is unchanged
    ("memory", "memory", "call.read_state", "lost_card", None, None, True),
    (W, "lost_card", "call.handoff", "lost_card", None, None, True),         # asked for by the outgoing agent
    (W, "products_loans", "call.handoff", "lost_card", None, None, False),
    (W, "products_loans", "call.joined", "lost_card", "products_loans", "products_loans", True),  # the incoming agent
    (W, "lost_card", "call.joined", "lost_card", "products_loans", "products_loans", False),  # the outgoing one cannot join for it
    (W, "lost_card", "tool.connector_call", "lost_card", "products_loans", None, True),
    (W, "products_loans", "tool.connector_call", "lost_card", "products_loans", None, False),  # the pending agent has no tool use yet
    (W, "lost_card", "tool.connector_result", "lost_card", "products_loans", None, True),
    (W, "products_loans", "tool.connector_result", "lost_card", "products_loans", None, False),
    (W, "products_loans", "call.transcript_write", "lost_card", "products_loans", None, True),  # plumbing in the swap window
    (W, "general_help", "call.transcript_write", "lost_card", "products_loans", None, False),
    (W, "products_loans", "call.summary_write", "lost_card", "products_loans", None, True),  # the background summary in the swap window
    (W, "general_help", "call.summary_write", "lost_card", "products_loans", None, False),
    (W, "front_door", "call.summary_write", "lost_card", None, None, False),
    (W, "front_door", "call.read_record", "lost_card", None, None, True),    # a resumed worker's first reads
    (W, "front_door", "call.caller_joined", "lost_card", None, None, True),
    (W, "front_door", "call.transcript_write", "lost_card", None, None, False),
    (W, "front_door", "call.voice_verify", "lost_card", None, None, False),
    # fail-safe routes (a person, a lock, a hang-up) also take the start claim and the pending agent: nothing strands the call
    (W, "front_door", "escalation.raise", "lost_card", None, None, True),   # ResumeFailed: the record was never read
    (W, "front_door", "escalation.read", "lost_card", None, None, True),
    (W, "front_door", "call.guard_flag", "lost_card", None, None, True),
    (W, "front_door", "call.closed", "lost_card", None, None, True),
    (W, "products_loans", "escalation.raise", "lost_card", "products_loans", None, True),  # a fault in the swap window
    (W, "products_loans", "call.guard_flag", "lost_card", "products_loans", None, True),
    (W, "products_loans", "call.closed", "lost_card", "products_loans", None, True),
    (W, "general_help", "escalation.raise", "lost_card", "products_loans", None, False),  # any other claim still refused
    (W, None, "call.closed", "lost_card", None, None, False),
    # a studio-built agent has no certificate of its own: the claim alone names it, checked the same way
    (W, "billing_helper", "bank.list_cards", "billing_helper", None, None, True),
    (W, "lost_card", "bank.list_cards", "billing_helper", None, None, False),
    (W, "billing_helper", "call.joined", "lost_card", "billing_helper", "billing_helper", True),
    # no active agent yet: nothing acts, but a person is still reached
    (W, "front_door", "bank.list_cards", None, None, None, False),
    (W, "", "call.transcript_write", None, None, None, False),
    (W, "front_door", "escalation.raise", None, None, None, True),
])
def test_matrix(peer, claim, action, active, pending, incoming, ok):
    assert (ai.mismatch(peer, claim, action, active, pending, incoming=incoming) is None) is ok


def test_mismatch_names_the_server_held_agent_never_the_claim():
    assert ai.mismatch(W, "x" * 500, "bank.list_cards", "lost_card", None) == "lost_card"
    assert ai.mismatch(W, "lost_card", "call.joined", "front_door", "products_loans", incoming="products_loans") == "products_loans"
    assert ai.mismatch(W, "lost_card", "call.joined", "front_door", None, incoming="x" * 40) == ""  # body.agent: never echoed


def test_settings_default_is_strict_and_bad_values_stop_startup():
    assert ai.settings({}) == "strict"
    for mode in ai.MODES:
        assert ai.settings({"SYNAPSE_AGENT_IDENTITY_CHECK": mode}) == mode
    with pytest.raises(ValueError):
        ai.settings({"SYNAPSE_AGENT_IDENTITY_CHECK": "on"})


# ---- the app ------------------------------------------------------------------------------------------------------

class Switch:
    """The peer a connection presents (the certificate), changed between requests."""
    def __init__(self, app):
        self.app, self.peer = app, None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope["state"] = {**scope.get("state", {}), "peer": self.peer}
        await self.app(scope, receive, send)


@pytest.fixture
def stack(tmp_path, monkeypatch):
    def build(mode=None):
        monkeypatch.delenv("SYNAPSE_AGENT_IDENTITY_CHECK", raising=False)
        if mode is not None:
            monkeypatch.setenv("SYNAPSE_AGENT_IDENTITY_CHECK", mode)
        chain = make_chain(tmp_path)
        app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), audit_chain=chain)
        sw = Switch(app)
        call = mk(page(app))
        assert verify(page(app), call).status_code == 200
        sw.peer = W
        w = TestClient(sw, base_url="http://127.0.0.1:8800", headers={"Origin": "http://127.0.0.1:8800"})
        return w, sw, call, chain, tmp_path
    return build


def as_(call, label):
    """Worker headers claiming `label`, as CallStateClient sends them after set_agent."""
    return {**worker(call), "X-Synapse-Agent": label} if label is not None else worker(call)


def hand_to_lost_card(w, call, by="front_door", joins="lost_card"):
    cid = call["call_id"]
    assert w.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=as_(call, by)).status_code == 200
    return w.post(f"/calls/{cid}/joined", json={"agent": "lost_card"}, headers=as_(call, joins))


def act(w, call, label, name="list_cards"):
    return w.post(f"/calls/{call['call_id']}/action/{name}", json={"card": "card-1"}, headers=as_(call, label)).status_code


def id_rows(chain):
    return [r for r in all_rows(chain) if r["rule_id"] in ("P-IDL", "P-IDS")]


def test_strict_refuses_a_claim_that_is_not_the_active_agent(stack):
    w, sw, call, chain, _ = stack("strict")
    cid = call["call_id"]
    assert w.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=as_(call, "lost_card")).status_code == 403  # the incoming agent cannot ask
    assert w.get(f"/calls/{cid}/state", headers=as_(call, None)).status_code == 403  # no claim
    assert hand_to_lost_card(w, call, joins="front_door").status_code == 403  # the outgoing agent cannot join for the incoming one
    assert w.post(f"/calls/{cid}/joined", json={"agent": "lost_card"}, headers=as_(call, "lost_card")).status_code == 200
    assert act(w, call, "lost_card") == 200  # the new active agent acts
    assert act(w, call, "front_door") == 403  # the old one is refused after the swap
    assert act(w, call, "products_loans") == 403
    assert act(w, call, "lost_card") == 200
    rows = id_rows(chain)
    assert rows and {r["rule_id"] for r in rows} == {"P-IDS"} and {r["subject"]["identity"] for r in rows} == {W}
    assert [r["reason"] for r in rows if r["action"] == "bank.list_cards"] == ["identity_mismatch: expected agent lost_card"]  # the second folds
    assert verify_ok(chain)


def test_default_mode_is_strict(stack):
    w, sw, call, chain, _ = stack()
    assert w.get(f"/calls/{call['call_id']}/state", headers=as_(call, "products_loans")).status_code == 403
    assert [r["rule_id"] for r in id_rows(chain)] == ["P-IDS"]


def verify_ok(chain):
    from synapse.audit.verify import verify_dir
    return verify_dir(chain.log_dir, chain.keys).ok


def test_non_worker_peer_and_no_certificate_are_unchanged(stack):
    w, sw, call, chain, _ = stack("strict")
    for peer in (None, "memory"):
        sw.peer = peer
        w.get(f"/calls/{call['call_id']}/state", headers=as_(call, "products_loans"))  # whatever the route table says, never this check
    assert id_rows(chain) == []


def test_log_mode_never_refuses_and_audits_the_would_be_refusal(stack):
    w, sw, call, chain, _ = stack("log")
    assert hand_to_lost_card(w, call, by="products_loans", joins="general_help").status_code == 200  # wrong claims on both, still served
    assert act(w, call, "front_door") == 200
    rows = id_rows(chain)
    assert [(r["action"], r["subject"]["identity"], r["reason"], r["decision"]) for r in rows] == [
        ("call.handoff", W, "identity_mismatch: expected agent front_door", "deny"),
        ("call.joined", W, "identity_mismatch: expected agent lost_card", "deny"),
        ("bank.list_cards", W, "identity_mismatch: expected agent lost_card", "deny"),
    ]
    assert {r["rule_id"] for r in rows} == {"P-IDL"}
    assert verify_ok(chain)


def test_off_mode_checks_nothing(stack):
    w, sw, call, chain, _ = stack("off")
    assert hand_to_lost_card(w, call, by="products_loans", joins="general_help").status_code == 200
    assert id_rows(chain) == []


def test_resume_start_claims_front_door(stack):
    """A resumed worker reads the record and reports the caller as front_door before on_enter moves it to the stored agent."""
    w, sw, call, chain, _ = stack("strict")
    cid = call["call_id"]
    assert hand_to_lost_card(w, call).status_code == 200
    fd = as_(call, "front_door")  # the new worker process: clients start as front_door
    assert w.get(f"/calls/{cid}/record", headers=fd).status_code == 200
    assert w.get(f"/calls/{cid}/state", headers=fd).status_code == 200
    assert w.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=fd).status_code == 200
    assert act(w, call, "front_door") == 403  # but it cannot act as front_door
    assert w.post(f"/calls/{cid}/transcript", json={"who": "agent", "text": "x", "seq": 1, "final": True}, headers=fd).status_code == 403
    assert act(w, call, "lost_card") == 200  # on_enter ran set_agent


def test_audit_rows_carry_the_certificate_and_the_server_held_agent_never_the_claim(stack):
    w, sw, call, chain, tp = stack("strict")
    hand_to_lost_card(w, call)
    assert act(w, call, "lost_card") == 200
    mine = chain_rows(chain, action="bank.list_cards")
    assert mine and all(x["subject"]["identity"] == W for x in mine)
    legacy = [json.loads(x) for x in (tp / "audit.jsonl").read_text().splitlines()]
    assert [(x["agent"], x["acting_agent"]) for x in legacy if x["action"] == "list_cards"] == [(W, "lost_card")]
    assert act(w, call, "forged-claim") == 403
    assert "forged-claim" not in json.dumps(all_rows(chain)) and "forged-claim" not in (tp / "audit.jsonl").read_text()


def test_a_peer_without_an_agent_identity_leaves_no_agent_field(stack):
    w, sw, call, chain, tp = stack("strict")
    legacy = [json.loads(x) for x in (tp / "audit.jsonl").read_text().splitlines()]
    assert all("agent" not in x for x in legacy)  # created and verified through the browser


def test_worker_end_by_the_wrong_agent(stack):
    w, sw, call, chain, _ = stack("strict")
    assert w.post(f"/calls/{call['call_id']}/end", headers=as_(call, "products_loans")).status_code == 403
    assert w.post(f"/calls/{call['call_id']}/end", headers=as_(call, "front_door")).status_code == 200


def test_resume_reads_leave_no_row_in_log_mode_but_an_action_does(stack):
    w, sw, call, chain, _ = stack("log")
    cid = call["call_id"]
    hand_to_lost_card(w, call)
    n = len(id_rows(chain))
    for path in ("record", "state"):
        assert w.get(f"/calls/{cid}/{path}", headers=as_(call, "front_door")).status_code == 200
    assert len(id_rows(chain)) == n
    assert act(w, call, "front_door") == 200 and len(id_rows(chain)) == n + 1


# ---- review fixes: route sweep, chat secrets, swap window, folding ---------------------------------------------------

BODIES = {"call.handoff": {"to": "lost_card"}, "call.joined": {"agent": "lost_card"}, "tool.connector_call": {"tool": "x", "req": "0" * 32},
          "tool.connector_result": {"tool": "x", "outcome": "ok", "req": "0" * 32},
          "tool.write": {"tool": "x", "version": "v001", "args": {}}, "tool.confirm": {"pending": "0" * 16}}


def worker_routes():
    import re
    from synapse.policy.routes import CALLSTATE_ROUTES, ESCALATION_ROUTES
    from synapse.policy.rules import RULES
    from synapse.pki.spec import AGENTS
    worker_actions = {a for r in RULES if r.identities == AGENTS and r.audiences == {"capability"} for a in r.actions}
    return sorted((k, s.action) for k, s in {**CALLSTATE_ROUTES, **ESCALATION_ROUTES}.items()
                  if s.listeners == {"internal"} and not s.static and s.action in worker_actions)


@pytest.mark.parametrize("key,action", worker_routes())
def test_every_worker_route_is_gated_by_the_identity_check(stack, monkeypatch, key, action):
    """A worker route added later without the gate fails here: the wrong agent is refused in strict, the right one is not."""
    import re
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    w, sw, call, chain, _ = stack("strict")
    method, path = key.split(" ", 1)
    path = re.sub(r"\{[^}]+\}", "0", path.replace("{call_id}", call["call_id"]))
    body = BODIES.get(action, {})
    # the call's active agent is front_door
    r = w.request(method, path, json=body if method != "GET" else None, headers=as_(call, "products_loans"))
    assert r.status_code == 403 and r.json() == {"detail": "identity not allowed"}, (key, r.status_code, r.text)
    assert [x["action"] for x in id_rows(chain) if x["rule_id"] == "P-IDS"][-1] == action
    right = "lost_card" if action == "call.joined" else "front_door"  # the incoming agent joins; the active one does the rest
    r = w.request(method, path, json=body if method != "GET" else None, headers=as_(call, right))
    assert not (r.status_code == 403 and r.text == '{"detail":"identity not allowed"}'), key


def test_chat_inbound_secret_is_not_given_to_a_non_active_agent(stack):
    w, sw, call, chain, _ = stack("strict")
    cid, app = call["call_id"], w.app.app
    hand_to_lost_card(w, call)
    row = app.state.store.add_inbound_chat(cid, "my pin")
    app.state.chat_raw[(cid, row["id"])] = ("pin", "4821", 10**12)
    [got] = w.get(f"/calls/{cid}/chat/inbound", headers=as_(call, "lost_card")).json()
    assert got["raw"] == "4821" and got["secret"] == "pin"  # the active agent reads it
    r = w.get(f"/calls/{cid}/chat/inbound", headers=as_(call, "front_door"))  # a resumed worker before set_agent: placeholder only
    assert r.status_code == 200 and "raw" not in r.json()[0] and "4821" not in r.text
    assert w.get(f"/calls/{cid}/chat/inbound", headers=as_(call, "products_loans")).status_code == 403


def test_pending_target_is_limited_to_what_the_swap_window_needs():
    for action in ("call.dob_verify", "call.forget_me", "call.voice_enrol", "call.voice_verify", "call.reset_verification",
                   "call.forget_voiceprint", "call.chat_verify_start", "call.chat_verify_code", "call.chat_expect", "call.handoff",
                   "bank.list_cards", "tool.connector_call"):
        assert ai.mismatch(W, "lost_card", action, "front_door", "lost_card") == "front_door", action
    for action in ("call.read_record", "call.transcript_write", "call.flow_turn", "call.chat_ack",
                   "call.guard_flag", "call.closed", "escalation.read", "escalation.raise"):
        assert ai.mismatch(W, "lost_card", action, "front_door", "lost_card") is None, action


def fail_safe(w, call, label):
    """The guard lock, the person read and raise, and the hang-up report, each claiming `label`: the identity refusals."""
    cid, h = call["call_id"], as_(call, label)
    rs = [w.post(f"/calls/{cid}/guard_flag", json={"kind": "other"}, headers=h),
          w.get(f"/calls/{cid}/directives", params={"after": 0, "wait": 0}, headers=h),
          w.post(f"/calls/{cid}/escalate", json={"trigger": "ai_flag", "reason": "cannot_help"}, headers=h),
          w.post(f"/calls/{cid}/closed", json={}, headers=h)]
    return [r.status_code for r in rs if r.status_code == 403 and r.json() == {"detail": "identity not allowed"}]


def test_a_start_claim_still_reaches_a_person_on_a_call_whose_agent_is_another(stack, monkeypatch):
    """Holding, ResumeFailed and escalate_without_session run before (or without) a record read: the claim is front_door."""
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    w, sw, call, chain, _ = stack("strict")
    assert hand_to_lost_card(w, call).status_code == 200
    assert act(w, call, "front_door") == 403  # the start claim still cannot act
    r = w.post(f"/calls/{call['call_id']}/escalate", json={"trigger": "ai_flag", "reason": "cannot_help"}, headers=as_(call, "front_door"))
    assert r.status_code == 200 and r.json()["eid"], r.text
    assert fail_safe(w, call, "front_door") == []


def test_the_swap_window_keeps_the_guard_lock_the_hang_up_and_a_person(stack, monkeypatch):
    """The incoming agent's on_enter moves the shared clients' claim before `joined`: the fail-safe routes still land."""
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    w, sw, call, chain, _ = stack("strict")
    cid = call["call_id"]
    assert w.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=as_(call, "front_door")).status_code == 200
    assert act(w, call, "lost_card") == 403  # the pending agent cannot act early
    assert fail_safe(w, call, "lost_card") == []
    assert fail_safe(w, call, "products_loans") == [403, 403, 403, 403]


def test_repeated_mismatches_fold(stack):
    w, sw, call, chain, _ = stack("log")
    for _ in range(120):
        w.get(f"/calls/{call['call_id']}/state", headers=as_(call, "products_loans"))
    rows = id_rows(chain)
    assert len(rows) == 3 and [r.get("suppressed", 0) for r in rows] == [0, 49, 49]


def connector_rows(chain):
    return [r for r in all_rows(chain) if r.get("action") == "tool.connector_call"]


# a registered tool is refused 403 "not in step" here: no step of the stack's flow lists it; the row still names it
@pytest.mark.parametrize("tool,ref,code", [("lookup_crm", "tool:lookup_crm", 403), ("no_such_tool", "tool:*", 403),
                                           ("a" * 64, "tool:*", 403), ("Bad Name!", None, 422), ("a" * 65, None, 422),
                                           ("registered_crm_lookup_tool_abc", "tool:registered_crm_lookup_tool_abc", 403),
                                           ("qzkwvxjhfrtbnmplcdgsyaeuoiqz", "tool:*", 403)])
def test_connector_call_audit_ref_is_the_grammar_form_and_never_a_raw_name(stack, monkeypatch, tmp_path, tool, ref, code):
    """A registered tool is named `tool:<name>`; an unregistered one is `tool:*`; an odd or long name is a clean 422. Never a 500."""
    export = tmp_path / "tools-export.json"
    export.write_text(json.dumps({"exported_at": __import__("time").time(), "tools": [{"name": "lookup_crm", "connector": "crm"}, {"name": "registered_crm_lookup_tool_abc", "connector": "crm"}]}))
    monkeypatch.setenv("TOOLS_EXPORT", str(export))
    monkeypatch.setenv("CONSOLE_CONNECTORS_FILE", str(tmp_path / "missing.json"))  # tier floor: strong_verified, an unverified caller is refused
    w, sw, call, chain, _ = stack("off")
    r = w.post(f"/calls/{call['call_id']}/action/connector_call", json={"tool": tool, "req": "0" * 32}, headers=as_(call, "front_door"))
    assert r.status_code == code, r.text
    rows = connector_rows(chain)
    assert all(x.get("resource_ref") in (ref, None) for x in rows) and (ref is None or rows)
    assert "no_such_tool" not in json.dumps(all_rows(chain)) and "Bad Name" not in json.dumps(all_rows(chain))
    assert ai and __import__("synapse.audit.verify", fromlist=["verify_dir"]).verify_dir(chain.log_dir, chain.keys).ok
