"""open_dispute through the action path every card action takes: the model's request (a transaction handle this call
listed), the caller's yes recorded by worker code, then one run. Policy (tier, the call's own handle, confirmed in the
window), the flow's confirm step and a review rule all apply; one dispute per transaction."""
import json
import os

import pytest
from fastapi.testclient import TestClient

from flow_registry_fixtures import ACTOR, CHANNEL, committed_flows
from synapse.callstate import review_rules
from synapse.callstate.app import create_app
from synapse.flow import lines, store
from synapse.providers.config import ConfigError
from test_callstate_staff_wiring import H, ORIGIN, STAFF, Clock, peer_client, w
from seeded import CATALOGUE

FLOW = """\
schema: 1
flow: dispute_test_line
description: Dispute a charge. Front door verifies, lost_card lists the payments and opens a dispute after a read-back.
start: front
steps:
  front:
    type: agent
    agent: front_door
    entry_line: GREETING
    tools: [check_verification]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_lost_card: help, timeout: bye, max_turns: bye}
  help:
    type: agent
    agent: lost_card
    tools: [list_transactions, open_dispute]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_front_door: front, confirm_open_dispute: dispute_confirm, timeout: bye, max_turns: bye}
  dispute_confirm:
    type: confirm
    action: open_dispute
    timeout_s: 120
    on: {yes: help, no: help, unclear: help, failed: help, timeout: help}
  bye: {type: end}
"""
RULES = {"schema": 1, "rules": [{"tool": "open_dispute", "approvers": ["agent"]}]}


class Room:
    def dispatch(self, agent_name, room, metadata):
        pass

    def remove_participant(self, room, identity):
        pass


def flows_with_dispute(tmp_path):
    root = committed_flows(tmp_path)
    store.add_candidate("dispute_test_line", FLOW, fmt="yaml", actor=ACTOR, channel=CHANNEL, root=root, cat=CATALOGUE)
    store.publish("dispute_test_line", "v001", actor=ACTOR, channel=CHANNEL, approval=None, reason="ready", root=root, cat=CATALOGUE)
    lines.bind("dispute_test", "dispute_test_line", "v001", number=None, label="Dispute", exposure="public", approval=None,
               actor=ACTOR, channel=CHANNEL, root=root)
    return root


@pytest.fixture
def app_c(tmp_path, monkeypatch):
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    monkeypatch.delenv("REVIEW_RULES_FILE", raising=False)

    def make(rules=None, **kw):
        if rules is not None:
            (tmp_path / "rules.json").write_text(json.dumps(rules))
            monkeypatch.setenv("REVIEW_RULES_FILE", str(tmp_path / "rules.json"))
        app = create_app(dispatcher=Room(), audit_path=str(tmp_path / "audit.jsonl"), clock=Clock(),
                         flows_root=flows_with_dispute(tmp_path / "f"), **kw)
        return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    return make


def at_help(app, c, verify=True):
    call = c.post("/calls", json={"line": "dispute_test"}).json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    cid = call["call_id"]
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=w(call)).status_code == 200
    if verify:
        assert c.post(f"/calls/{cid}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
                      headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
        assert c.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=w(call)).status_code == 200
        assert c.post(f"/calls/{cid}/joined", json={"agent": "lost_card"}, headers=w(call)).status_code == 200
    return call


def act(c, call, name, txn="txn-2", reason=""):
    return c.post(f"/calls/{call['call_id']}/action/{name}", json={"txn": txn, "reason": reason}, headers=w(call))


def disputes(app):
    return app.state.bank.execute("SELECT txn_id, customer_id, reason FROM disputes").fetchall()


def step(app, call):
    return app.state.calls[call["call_id"]]["flow"]["pos"]["step"]


def refused(r, reason):
    return r.status_code == 403 and r.json()["detail"] == reason


def listed(app, c, call):
    txns = act(c, call, "list_transactions").json()["transactions"]
    return {t["txn"]: t for t in txns}


def test_a_dispute_is_read_back_confirmed_and_opened_once(app_c):
    app, c = app_c()
    call = at_help(app, c)
    t = listed(app, c, call)["txn-2"]
    r = act(c, call, "request_dispute", reason="I never made this payment, card 4111111111111111")
    assert r.status_code == 200, r.text
    assert r.json() == {"txn": "txn-2", "amount": t["amount"], "description": t["description"], "posted": t["posted"]}
    assert step(app, call) == "dispute_confirm"
    assert refused(act(c, call, "open_dispute"), "not confirmed")  # asked, no yes yet
    assert act(c, call, "confirm_dispute").json() == {"confirmed": True}
    r = act(c, call, "open_dispute")
    assert r.status_code == 200 and r.json() == {"txn": "txn-2", "opened": True}
    [(txn_id, cust, reason)] = disputes(app)
    assert cust == "C1001" and txn_id == app.state.calls[call["call_id"]]["txns"]["txn-2"]
    assert "4111111111111111" not in reason and len(reason) <= 200  # the caller's words, masked, as data
    assert step(app, call) == "help"
    assert refused(act(c, call, "open_dispute"), "not confirmed")  # the replay writes nothing
    assert refused(act(c, call, "request_dispute"), "already disputed")
    assert len(disputes(app)) == 1


def test_no_yes_or_a_yes_for_another_transaction_opens_nothing(app_c):
    app, c = app_c()
    call = at_help(app, c)
    listed(app, c, call)
    assert refused(act(c, call, "confirm_dispute"), "no pending dispute for this transaction")
    assert act(c, call, "request_dispute").status_code == 200
    assert refused(act(c, call, "confirm_dispute", txn="txn-3"), "no pending dispute for this transaction")
    assert refused(act(c, call, "open_dispute", txn="txn-3"), "not confirmed")
    assert act(c, call, "confirm_dispute").status_code == 200
    app.state.calls[call["call_id"]]["pending"]["confirmed_at"] -= 121  # the yes lapses after the window
    assert refused(act(c, call, "open_dispute"), "not confirmed")
    assert disputes(app) == []


def test_a_transaction_this_call_did_not_list_and_a_low_tier_are_refused(app_c):
    app, c = app_c()
    call = at_help(app, c)
    assert refused(act(c, call, "request_dispute"), "unknown transaction")  # no list first: no handle
    listed(app, c, call)
    assert refused(act(c, call, "request_dispute", txn="TXN-1001"), "unknown transaction")  # the bank's id is not a handle
    app.state.calls[call["call_id"]]["record"].tier = "voice_verified"
    assert refused(act(c, call, "request_dispute"), "tier too low")
    assert disputes(app) == []


def test_a_review_rule_holds_the_yes_and_the_run_until_a_person_approves(app_c):
    app, c = app_c(RULES)
    call = at_help(app, c)
    t = listed(app, c, call)["txn-2"]
    r = act(c, call, "request_dispute")
    rid = r.json()["review"]["id"]
    assert refused(act(c, call, "confirm_dispute"), "review pending")
    con = peer_client(app, "console")
    con.headers.update({**H, "X-Staff-Id": "agent-0001", "X-Staff-Role": "agent"})
    [a] = con.get("/staff/approvals").json()["approvals"]
    assert a["tool"] == "open_dispute" and a["card"] is None and a["options"] == []
    assert a["payload"] == {"txn": "txn-2", "amount": t["amount"], "description": t["description"], "posted": t["posted"]}
    a = con.post(f"/staff/approvals/{rid}/claim", json={"version": a["version"]}).json()
    assert con.post(f"/staff/approvals/{rid}/decide", json={"outcome": "edit", "version": a["version"], "card": "card-2"}).status_code == 400
    assert con.post(f"/staff/approvals/{rid}/decide", json={"outcome": "approve", "version": a["version"]}).json()["state"] == "approved"
    got = c.get(f"/calls/{call['call_id']}/review", params={"id": rid}, headers=w(call)).json()
    assert got["state"] == "approved" and "card" not in got
    assert act(c, call, "confirm_dispute").status_code == 200
    assert act(c, call, "open_dispute").status_code == 200 and len(disputes(app)) == 1


def test_a_rule_cannot_offer_a_card_edit_on_a_dispute(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"schema": 1, "rules": [{"tool": "open_dispute", "approvers": ["agent"], "edit": ["card"]}]}))
    with pytest.raises(ConfigError):
        review_rules.load(str(p))


def opened(app, c):
    call = at_help(app, c)
    listed(app, c, call)
    assert act(c, call, "request_dispute", reason="not mine").status_code == 200
    assert act(c, call, "confirm_dispute").status_code == 200
    assert act(c, call, "open_dispute").status_code == 200
    return call


def test_the_database_holds_one_dispute_per_transaction_even_past_the_route(app_c):
    import psycopg
    app, c = app_c()
    opened(app, c)
    [(txn_id, cust, _)] = disputes(app)
    if app.state.store.backend != "postgres":
        pytest.skip("Postgres only: run with STORE_BACKENDS=postgres (SQLite relies on its file lock, pgconn.add_unique, as card_orders does)")
    with pytest.raises(psycopg.errors.UniqueViolation), app.state.lock, app.state.store.tx():
        app.state.bank.execute("INSERT INTO disputes(txn_id, customer_id, reason) VALUES(?,?,?)", (txn_id, cust, "again"))
    assert len(disputes(app)) == 1


def test_forget_me_erases_the_callers_disputes_and_their_words(app_c):
    app, c = app_c(memory_delete=lambda customer_id: 0)
    call = opened(app, c)
    assert len(disputes(app)) == 1
    cid = call["call_id"]
    app.state.calls[cid]["record"].active = "front_door"  # forget_me is the entry agent's tool
    assert c.post(f"/calls/{cid}/forget/confirm", json={"scope": "everything"}, headers=w(call)).status_code == 200
    assert c.post(f"/calls/{cid}/forget", headers=w(call)).json() == {"done": True}
    assert disputes(app) == []


def reviewed(app, c):
    """A dispute a person approved and the call opened: the review row's payload holds the caller's own words."""
    call = at_help(app, c)
    listed(app, c, call)
    rid = act(c, call, "request_dispute", reason="not mine at all").json()["review"]["id"]
    con = peer_client(app, "console")
    con.headers.update({**H, "X-Staff-Id": "agent-0001", "X-Staff-Role": "agent"})
    [a] = con.get("/staff/approvals").json()["approvals"]
    a = con.post(f"/staff/approvals/{rid}/claim", json={"version": a["version"]}).json()
    assert con.post(f"/staff/approvals/{rid}/decide", json={"outcome": "approve", "version": a["version"]}).json()["state"] == "approved"
    assert act(c, call, "confirm_dispute").status_code == 200 and act(c, call, "open_dispute").status_code == 200
    assert "not mine at all" in review_args(app)
    return call


def review_args(app):
    return " ".join(r[0] for r in app.state.bank.execute("SELECT args FROM hitl_reviews").fetchall())


def test_forget_me_erases_a_reviews_copy_of_the_callers_words(app_c):
    app, c = app_c(RULES, memory_delete=lambda customer_id: 0)
    call = reviewed(app, c)
    cid = call["call_id"]
    app.state.calls[cid]["record"].active = "front_door"  # forget_me is the entry agent's tool
    assert c.post(f"/calls/{cid}/forget/confirm", json={"scope": "everything"}, headers=w(call)).status_code == 200
    assert c.post(f"/calls/{cid}/forget", headers=w(call)).json() == {"done": True}
    assert "not mine" not in review_args(app) and "payload" not in review_args(app)
    assert [r[0] for r in app.state.bank.execute("SELECT state FROM hitl_reviews")] == ["approved"]  # the decision stays


def test_the_retention_purge_erases_a_reviews_payload_once_it_is_past_the_window(app_c, monkeypatch):
    import time
    from datetime import datetime, timezone

    from test_callstate_chat_purge import run_once
    monkeypatch.setenv("CHAT_RETENTION_DAYS", "30")
    app, c = app_c(RULES)
    reviewed(app, c)
    run_once(app.state.store, {}, now=datetime.fromtimestamp(time.time() + 29 * 86400, timezone.utc))
    assert "not mine at all" in review_args(app)  # inside the window: kept
    run_once(app.state.store, {}, now=datetime.fromtimestamp(time.time() + 31 * 86400, timezone.utc))
    assert "not mine" not in review_args(app) and "payload" not in review_args(app)


def test_on_the_graph_engine_a_dispute_waits_for_a_person_who_approves_with_a_note(app_c, monkeypatch):
    """Postgres and FLOW_EXEC=graph: the same dispute line runs through its compiled graph; the review rule holds the yes,
    the person approves with a note (kept masked on the staff side, never relayed), then one dispute opens."""
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("the graph engine runs on Postgres only")
    pytest.importorskip("langgraph.checkpoint.postgres")
    from synapse.callstate import graphexec, hitl
    monkeypatch.setenv("FLOW_EXEC", "graph")
    app, c = app_c(RULES)
    call = at_help(app, c)
    assert app.state.calls[call["call_id"]]["flow"]["exec"] == "graph"
    listed(app, c, call)
    rid = act(c, call, "request_dispute", reason="not mine").json()["review"]["id"]
    assert refused(act(c, call, "confirm_dispute"), "review pending")
    con = peer_client(app, "console")
    con.headers.update({**H, "X-Staff-Id": "agent-0001", "X-Staff-Role": "agent"})
    [a] = con.get("/staff/approvals").json()["approvals"]
    assert a["payload"]["reason"] == "not mine"  # the caller's words the run stores, masked, are part of what is approved
    a = con.post(f"/staff/approvals/{rid}/claim", json={"version": a["version"]}).json()
    note = "checked with the merchant, card 4111111111111111"
    assert con.post(f"/staff/approvals/{rid}/decide", json={"outcome": "approve", "version": a["version"], "note": note}).json()["state"] == "approved"
    got = c.get(f"/calls/{call['call_id']}/review", params={"id": rid}, headers=w(call)).json()
    assert "note" not in json.dumps(got) and "merchant" not in json.dumps(got)  # the worker never gets the note
    assert act(c, call, "confirm_dispute").status_code == 200
    assert act(c, call, "open_dispute").status_code == 200 and len(disputes(app)) == 1
    [fb] = hitl.feedback(app.state.bank, call["call_id"])
    assert (fb["tool"], fb["outcome"]) == ("open_dispute", "approved") and "merchant" in fb["note"] and "4111111111111111" not in fb["note"]
    nodes = [t["node"] for t in graphexec.timeline(app.state.store.conn, call["call_id"])]
    assert "dispute_confirm__enter" in nodes and nodes.count("help__enter") >= 2  # through the graph, to the confirm and back
