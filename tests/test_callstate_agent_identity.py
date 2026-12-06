"""Task 4: call-state's cross-check of the certificate's agent identity against the call's server-held active agent."""
import json

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from synapse.policy import agent_identity as ai
from test_callstate_policy import FakeDispatcher, chain_rows, make_chain, mk, page, verify, worker, all_rows

FD, LC, PL, GH = "agent-front-door", "agent-lost-card", "agent-products-loans", "agent-general-help"


# ---- the pure rule ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("who,action,active,pending,incoming,legacy,ok", [
    (LC, "bank.list_cards", "lost_card", None, None, True, True),
    (PL, "bank.list_cards", "lost_card", None, None, True, False),
    (FD, "bank.list_cards", "lost_card", None, None, True, False),
    ("agent", "bank.list_cards", "lost_card", None, None, True, True),
    ("agent", "bank.list_cards", "lost_card", None, None, False, False),
    (None, "bank.list_cards", "lost_card", None, None, False, True),        # no certificate: not this check's business
    ("console", "bank.list_cards", "lost_card", None, None, False, True),   # a non-agent peer is unchanged
    ("memory", "call.read_state", "lost_card", None, None, False, True),
    (LC, "call.handoff", "lost_card", None, None, True, True),              # asked for by the outgoing agent
    (PL, "call.handoff", "lost_card", None, None, True, False),
    (PL, "call.joined", "lost_card", "products_loans", "products_loans", True, True),  # the incoming agent
    (LC, "call.joined", "lost_card", "products_loans", "products_loans", True, False),  # the outgoing one cannot join for it
    (LC, "tool.connector_call", "lost_card", "products_loans", None, True, True),
    (PL, "tool.connector_call", "lost_card", "products_loans", None, True, False),  # the pending agent has no tool use yet
    (LC, "tool.connector_result", "lost_card", "products_loans", None, True, True),
    (PL, "tool.connector_result", "lost_card", "products_loans", None, True, False),
    (PL, "call.transcript_write", "lost_card", "products_loans", None, True, True),  # plumbing in the swap window
    (GH, "call.transcript_write", "lost_card", "products_loans", None, True, False),
    (PL, "call.summary_write", "lost_card", "products_loans", None, True, True),  # the background summary in the swap window
    (GH, "call.summary_write", "lost_card", "products_loans", None, True, False),
    (FD, "call.summary_write", "lost_card", None, None, True, False),
    (FD, "call.read_record", "lost_card", None, None, True, True),          # a resumed worker's first reads
    (FD, "call.caller_joined", "lost_card", None, None, True, True),
    (FD, "call.transcript_write", "lost_card", None, None, True, False),
    (FD, "call.voice_verify", "lost_card", None, None, True, False),
])
def test_matrix(who, action, active, pending, incoming, legacy, ok):
    assert (ai.mismatch(who, action, active, pending, incoming=incoming, legacy_ok=legacy) is None) is ok


def test_settings_defaults_and_bad_values():
    assert ai.settings({}) == ("log", True)
    assert ai.settings({"SYNAPSE_AGENT_IDENTITY_CHECK": "strict"}) == ("strict", False)
    assert ai.settings({"SYNAPSE_AGENT_IDENTITY_CHECK": "strict", "SYNAPSE_AGENT_IDENTITY_LEGACY": "1"}) == ("strict", True)
    assert ai.settings({"SYNAPSE_AGENT_IDENTITY_CHECK": "off"})[0] == "off"
    for bad in ({"SYNAPSE_AGENT_IDENTITY_CHECK": "on"}, {"SYNAPSE_AGENT_IDENTITY_LEGACY": "yes"}):
        with pytest.raises(ValueError):
            ai.settings(bad)


# ---- the app ------------------------------------------------------------------------------------------------------

class Switch:
    """The peer a connection presents, changed between requests (the certificate the worker picks)."""
    def __init__(self, app):
        self.app, self.peer = app, None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope["state"] = {**scope.get("state", {}), "peer": self.peer}
        await self.app(scope, receive, send)


@pytest.fixture
def stack(tmp_path, monkeypatch):
    def build(mode=None, legacy=None):
        for k, v in (("SYNAPSE_AGENT_IDENTITY_CHECK", mode), ("SYNAPSE_AGENT_IDENTITY_LEGACY", legacy)):
            monkeypatch.delenv(k, raising=False)
            if v is not None:
                monkeypatch.setenv(k, v)
        chain = make_chain(tmp_path)
        app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), audit_chain=chain)
        sw = Switch(app)
        call = mk(page(app))
        assert verify(page(app), call).status_code == 200
        w = TestClient(sw, base_url="http://127.0.0.1:8800", headers={"Origin": "http://127.0.0.1:8800"})
        return w, sw, call, chain, tmp_path
    return build


def hand_to_lost_card(w, sw, call, by=FD, joins=LC):
    cid, h = call["call_id"], worker(call)
    sw.peer = by
    assert w.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=h).status_code == 200
    sw.peer = joins
    return w.post(f"/calls/{cid}/joined", json={"agent": "lost_card"}, headers=h)


def act(w, call, name="list_cards"):
    return w.post(f"/calls/{call['call_id']}/action/{name}", json={"card": "card-1"}, headers=worker(call)).status_code


def id_rows(chain):
    return [r for r in all_rows(chain) if r["rule_id"] in ("P-IDL", "P-IDS")]


def test_strict_swap_sequence(stack):
    w, sw, call, chain, _ = stack("strict", "0")
    cid = call["call_id"]
    sw.peer = LC
    assert w.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=worker(call)).status_code == 403  # the incoming agent cannot ask
    sw.peer = "agent"
    assert w.get(f"/calls/{cid}/state", headers=worker(call)).status_code == 403  # bare agent: strict, legacy off
    assert hand_to_lost_card(w, sw, call, by=FD, joins=FD).status_code == 403  # the outgoing cert cannot join for the incoming agent
    assert hand_to_lost_card(w, sw, call, by=FD, joins=LC).status_code == 200
    assert act(w, call) == 200  # the new cert acts
    sw.peer = FD
    assert act(w, call) == 403  # the old cert is refused after the swap
    sw.peer = PL
    assert act(w, call) == 403
    sw.peer = LC
    assert act(w, call) == 200
    rows = id_rows(chain)
    assert rows and {r["rule_id"] for r in rows} == {"P-IDS"}
    assert verify_ok(chain)


def verify_ok(chain):
    from synapse.audit.verify import verify_dir
    return verify_dir(chain.log_dir, chain.keys).ok


def test_strict_legacy_flag_accepts_the_bare_agent(stack):
    w, sw, call, chain, _ = stack("strict", "1")
    sw.peer = "agent"
    assert w.get(f"/calls/{call['call_id']}/state", headers=worker(call)).status_code == 200
    assert id_rows(chain) == []


def test_non_agent_peer_and_no_certificate_are_unchanged(stack):
    w, sw, call, chain, _ = stack("strict", "0")
    for peer in (None, "memory"):
        sw.peer = peer
        w.get(f"/calls/{call['call_id']}/state", headers=worker(call))  # whatever the route table says, never this check
    assert id_rows(chain) == []


def test_log_mode_never_refuses_and_audits_the_would_be_refusal(stack):
    w, sw, call, chain, _ = stack("log")
    assert hand_to_lost_card(w, sw, call, by=PL, joins=GH).status_code == 200  # wrong agents on both calls, still served
    sw.peer = FD
    assert act(w, call) == 200
    sw.peer = "agent"
    assert act(w, call) == 200
    rows = id_rows(chain)
    assert [(r["action"], r["subject"]["identity"], r["reason"], r["decision"]) for r in rows] == [
        ("call.handoff", PL, f"identity_mismatch: expected {FD}", "deny"),
        ("call.joined", GH, f"identity_mismatch: expected {LC}", "deny"),
        ("bank.list_cards", FD, f"identity_mismatch: expected {LC}", "deny"),
    ]  # the bare agent leaves no row in log mode
    assert {r["rule_id"] for r in rows} == {"P-IDL"}
    assert verify_ok(chain)


def test_off_mode_checks_nothing(stack):
    w, sw, call, chain, _ = stack("off")
    assert hand_to_lost_card(w, sw, call, by=PL, joins=GH).status_code == 200
    assert id_rows(chain) == []


def test_default_mode_is_log(stack):
    w, sw, call, chain, _ = stack()
    sw.peer = PL
    assert w.get(f"/calls/{call['call_id']}/state", headers=worker(call)).status_code == 200
    assert [r["rule_id"] for r in id_rows(chain)] == ["P-IDL"]


def test_resume_start_with_front_door_certificate(stack):
    """A resumed worker reads the record and reports the caller as front_door before on_enter moves it to the stored agent."""
    w, sw, call, chain, _ = stack("strict", "0")
    cid = call["call_id"]
    assert hand_to_lost_card(w, sw, call).status_code == 200
    sw.peer = FD  # the new worker process: clients start as front_door
    assert w.get(f"/calls/{cid}/record", headers=worker(call)).status_code == 200
    assert w.get(f"/calls/{cid}/state", headers=worker(call)).status_code == 200
    assert w.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=worker(call)).status_code == 200
    assert act(w, call) == 403  # but it cannot act as front_door
    assert w.post(f"/calls/{cid}/transcript", json={"who": "agent", "text": "x", "seq": 1, "final": True}, headers=worker(call)).status_code == 403
    sw.peer = LC  # on_enter ran set_agent
    assert act(w, call) == 200


def test_audit_rows_carry_the_certificate_identity_not_the_header(stack, tmp_path):
    w, sw, call, chain, tp = stack("strict", "0")
    hand_to_lost_card(w, sw, call)
    r = w.post(f"/calls/{call['call_id']}/action/list_cards", json={"card": "card-1"},
               headers={**worker(call), "X-Synapse-Agent": "products_loans"})  # a forged label, ignored
    assert r.status_code == 200
    mine = [x for x in chain_rows(chain, action="bank.list_cards")]
    assert mine and all(x["subject"]["identity"] == LC for x in mine)
    legacy = [json.loads(x) for x in (tp / "audit.jsonl").read_text().splitlines()]
    assert [x["agent"] for x in legacy if x["action"] == "list_cards"] == [LC]
    assert all("products_loans" not in json.dumps(x) for x in legacy if x.get("agent"))
    sw.peer = PL
    w.post(f"/calls/{call['call_id']}/action/list_cards", json={"card": "card-1"}, headers={**worker(call), "X-Synapse-Agent": "lost_card"})
    [row] = [x for x in id_rows(chain)][-1:]
    assert row["subject"]["identity"] == PL and "lost_card" not in row["reason"].replace(LC, "")


def test_a_peer_without_an_agent_identity_leaves_no_agent_field(stack):
    w, sw, call, chain, tp = stack("strict", "0")
    legacy = [json.loads(x) for x in (tp / "audit.jsonl").read_text().splitlines()]
    assert all("agent" not in x for x in legacy)  # created and verified through the browser


def test_worker_end_by_the_wrong_agent(stack):
    w, sw, call, chain, _ = stack("strict", "0")
    sw.peer = PL
    assert w.post(f"/calls/{call['call_id']}/end", headers=worker(call)).status_code == 403
    sw.peer = FD
    assert w.post(f"/calls/{call['call_id']}/end", headers=worker(call)).status_code == 200


def test_resume_reads_leave_no_row_in_log_mode_but_an_action_does(stack):
    w, sw, call, chain, _ = stack("log")
    cid = call["call_id"]
    hand_to_lost_card(w, sw, call)
    n = len(id_rows(chain))
    sw.peer = FD
    for path in ("record", "state"):
        assert w.get(f"/calls/{cid}/{path}", headers=worker(call)).status_code == 200
    assert len(id_rows(chain)) == n
    assert act(w, call) == 200 and len(id_rows(chain)) == n + 1


# ---- review fixes: route sweep, chat secrets, swap window, folding ---------------------------------------------------

BODIES = {"call.handoff": {"to": "lost_card"}, "call.joined": {"agent": "lost_card"}, "tool.connector_call": {"tool": "x", "req": "0" * 32},
          "tool.connector_result": {"tool": "x", "outcome": "ok", "req": "0" * 32}}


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
    w, sw, call, chain, _ = stack("strict", "0")
    method, path = key.split(" ", 1)
    path = re.sub(r"\{[^}]+\}", "0", path.replace("{call_id}", call["call_id"]))
    body = BODIES.get(action, {})
    sw.peer = PL  # the call's active agent is front_door
    r = w.request(method, path, json=body if method != "GET" else None, headers=worker(call))
    assert r.status_code == 403 and r.json() == {"detail": "identity not allowed"}, (key, r.status_code, r.text)
    assert [x["action"] for x in id_rows(chain) if x["rule_id"] == "P-IDS"][-1] == action
    sw.peer = LC if action == "call.joined" else FD  # the incoming agent joins; the active one does the rest
    r = w.request(method, path, json=body if method != "GET" else None, headers=worker(call))
    assert not (r.status_code == 403 and r.text == '{"detail":"identity not allowed"}'), key


def test_chat_inbound_secret_is_not_given_to_a_non_active_agent(stack):
    w, sw, call, chain, _ = stack("strict", "0")
    cid, app = call["call_id"], w.app.app
    hand_to_lost_card(w, sw, call)
    row = app.state.store.add_inbound_chat(cid, "my pin")
    app.state.chat_raw[(cid, row["id"])] = ("pin", "4821", 10**12)
    sw.peer = LC
    [got] = w.get(f"/calls/{cid}/chat/inbound", headers=worker(call)).json()
    assert got["raw"] == "4821" and got["secret"] == "pin"  # the active agent reads it
    sw.peer = FD  # a resumed worker before set_agent: placeholder only
    r = w.get(f"/calls/{cid}/chat/inbound", headers=worker(call))
    assert r.status_code == 200 and "raw" not in r.json()[0] and "4821" not in r.text
    sw.peer = PL
    assert w.get(f"/calls/{cid}/chat/inbound", headers=worker(call)).status_code == 403


def test_pending_target_is_limited_to_what_the_swap_window_needs():
    for action in ("call.dob_verify", "call.forget_me", "call.voice_enrol", "call.voice_verify", "call.reset_verification",
                   "call.forget_voiceprint", "call.chat_verify_start", "call.chat_verify_code", "call.guard_flag", "call.chat_expect"):
        assert ai.mismatch(LC, action, "front_door", "lost_card") == FD, action
    for action in ("call.read_record", "call.transcript_write", "call.flow_turn", "call.chat_ack"):
        assert ai.mismatch(LC, action, "front_door", "lost_card") is None, action


def test_repeated_mismatches_fold(stack):
    w, sw, call, chain, _ = stack("log")
    sw.peer = PL
    for _ in range(120):
        w.get(f"/calls/{call['call_id']}/state", headers=worker(call))
    rows = id_rows(chain)
    assert len(rows) == 3 and [r.get("suppressed", 0) for r in rows] == [0, 49, 49]


def connector_rows(chain):
    return [r for r in all_rows(chain) if r.get("action") == "tool.connector_call"]


# a registered tool is refused 403 "not in step" here: no step of the stack's flow lists it; the row still names it
@pytest.mark.parametrize("tool,ref,code", [("lookup_crm", "tool:lookup_crm", 403), ("no_such_tool", "tool:*", 403),
                                           ("a" * 64, "tool:*", 403), ("Bad Name!", None, 422), ("a" * 65, None, 422)])
def test_connector_call_audit_ref_is_the_grammar_form_and_never_a_raw_name(stack, monkeypatch, tmp_path, tool, ref, code):
    """A registered tool is named `tool:<name>`; an unregistered one is `tool:*`; an odd or long name is a clean 422. Never a 500."""
    export = tmp_path / "tools-export.json"
    export.write_text(json.dumps({"exported_at": __import__("time").time(), "tools": [{"name": "lookup_crm", "connector": "crm"}]}))
    monkeypatch.setenv("TOOLS_EXPORT", str(export))
    monkeypatch.setenv("CONSOLE_CONNECTORS_FILE", str(tmp_path / "missing.json"))  # tier floor: strong_verified, an unverified caller is refused
    w, sw, call, chain, _ = stack("off", None)
    sw.peer = FD
    r = w.post(f"/calls/{call['call_id']}/action/connector_call", json={"tool": tool, "req": "0" * 32}, headers=worker(call))
    assert r.status_code == code, r.text
    rows = connector_rows(chain)
    assert all(x.get("resource_ref") in (ref, None) for x in rows) and (ref is None or rows)
    assert "no_such_tool" not in json.dumps(all_rows(chain)) and "Bad Name" not in json.dumps(all_rows(chain))
    assert ai and __import__("synapse.audit.verify", fromlist=["verify_dir"]).verify_dir(chain.log_dir, chain.keys).ok
