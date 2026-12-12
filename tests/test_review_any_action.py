"""A staff review holds any confirmed write the rules file names, not only card actions: which tools are reviewable comes from
the catalogue (a request/confirm/run triple, or a tool spec that writes after a read-back), never a list in call-state's
code. The reviewer sees the exact payload the run will use; the run waits for that approval and spends it once."""
import json
import os

import pytest

from synapse.callstate import review_rules
from synapse.providers.config import ConfigError
from test_callstate_staff_wiring import H, STAFF, peer_client
from test_voice_callstate import keypad, make_env

RULES = {"schema": 1, "rules": [{"tool": "forget_me", "approvers": ["supervisor"]}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    (tmp_path / "rules.json").write_text(json.dumps(RULES))
    monkeypatch.setenv("REVIEW_RULES_FILE", str(tmp_path / "rules.json"))
    e = make_env(tmp_path, memory_delete=lambda customer_id: 0)
    assert keypad(e).status_code == 200
    e.desk = peer_client(e.app, "console")
    e.desk.headers.update({**H, "X-Staff-Id": "sup-0002", "X-Staff-Role": "supervisor"})
    return e


def yes(e, scope="everything"):
    return e.c.post(f"/calls/{e.id}/forget/confirm", json={"scope": scope}, headers=e.auth)


def forget(e):
    return e.c.post(f"/calls/{e.id}/forget", headers=e.auth)


def decide(e, outcome, **kw):
    [a] = e.desk.get("/staff/approvals").json()["approvals"]
    a = e.desk.post(f"/staff/approvals/{a['id']}/claim", json={"version": a["version"]}).json()
    return a, e.desk.post(f"/staff/approvals/{a['id']}/decide", json={"outcome": outcome, "version": a["version"], **kw})


def test_which_tools_are_reviewable_comes_from_the_catalogue():
    known = review_rules.reviewable()
    assert {"request_freeze", "order_replacement_card", "open_dispute", "forget_me"} <= set(known)
    assert known["forget_me"] is None  # gated by its own routes: no request/confirm/run actions
    for tool in ("end_call", "verify_caller", "list_cards"):  # writes with no read-back, and reads, are never held
        with pytest.raises(ConfigError):
            review_rules.parse(json.dumps({"schema": 1, "rules": [{"tool": tool, "approvers": ["agent"]}]}))
    with pytest.raises(ConfigError):
        review_rules.parse(json.dumps({"schema": 1, "rules": [{"tool": "forget_me", "approvers": ["agent"], "edit": ["card"]}]}))


def test_a_forget_waits_for_a_person_who_sees_the_exact_payload_and_runs_once_after_approval(env):
    e = env
    r = yes(e)
    assert r.status_code == 200 and r.json()["confirmed"] is True
    rid = r.json()["review"]["id"]
    assert (forget(e).status_code, forget(e).json()["detail"]) == (403, "review pending")  # the yes alone is not enough
    [a] = e.desk.get("/staff/approvals").json()["approvals"]
    assert (a["id"], a["tool"], a["payload"], a["card"], a["options"]) == (rid, "forget_me", {"scope": "everything"}, None, [])
    a, d = decide(e, "approve")
    assert d.json()["state"] == "approved"
    assert e.c.get(f"/calls/{e.id}/review", params={"id": rid}, headers=e.auth).json()["state"] == "approved"
    assert forget(e).json() == {"done": True}
    assert forget(e).status_code == 403  # the yes and the approval are spent
    rows = [json.loads(x) for x in e.audit_path.read_text().splitlines()]
    assert ("review", "allowed", "review opened") in [(r["action"], r["outcome"], r["reason"]) for r in rows]


def test_a_rejected_forget_never_runs_and_a_new_yes_opens_a_new_review(env):
    e = env
    rid = yes(e).json()["review"]["id"]
    _, d = decide(e, "reject")
    assert d.json()["state"] == "rejected"
    assert forget(e).json()["detail"] in ("review pending", "not confirmed")
    again = yes(e).json()["review"]["id"]
    assert again != rid


def test_an_approval_not_used_within_the_confirm_window_is_void_and_a_new_yes_asks_a_person_again(env, monkeypatch):
    import time

    from synapse.callstate.app import CONFIRM_TTL
    e = env
    rid = yes(e).json()["review"]["id"]
    decide(e, "approve")
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + CONFIRM_TTL + 1)
    assert (forget(e).status_code, forget(e).json()["detail"]) == (403, "review pending")  # the approval is stale
    again = yes(e).json()["review"]["id"]
    assert again != rid and forget(e).json()["detail"] == "review pending"
    assert e.c.get(f"/calls/{e.id}/review", params={"id": rid}, headers=e.auth).json()["state"] == "approved"


def test_a_review_for_one_scope_never_lets_the_other_scope_run(env):
    e = env
    yes(e, "voice")
    decide(e, "approve")
    assert forget(e).status_code == 403  # approved: the voice profile only
    assert e.c.delete(f"/calls/{e.id}/voiceprint", headers=e.auth).json() == {"deleted": True}


def test_without_a_rule_a_forget_is_not_held(tmp_path, monkeypatch):
    monkeypatch.delenv("REVIEW_RULES_FILE", raising=False)
    e = make_env(tmp_path, memory_delete=lambda customer_id: 0)
    assert keypad(e).status_code == 200
    assert "review" not in yes(e).json()
    assert forget(e).json() == {"done": True}
