"""Settings that follow the agent definitions: its queue, its model role, its retrieval scope, its audit ref."""
import json
import shutil
import sqlite3
from dataclasses import replace

from test_staff_escalation import World

from synapse.callstate.app import agent_ref, routing_queue
from synapse.escalation.store import EscalationStore
from synapse.providers import roles
from synapse.providers.config import load_config
from synapse.providers.registry import Providers
from synapse.studio.load_agent import seed_snapshot
from synapse.studio.seed import SEED_ROOT, seed_bodies

NEW = {"flow": {"studio": {"agents": {"mortgages": {"definition": {"routing": {"menu": "mortgages", "queue": "vip"}}},
                                      "plain": {"definition": {"routing": None}}}}}}


def test_an_agents_escalation_lands_on_its_queue():
    s = EscalationStore(sqlite3.connect(":memory:", isolation_level=None))
    s.conn.execute("INSERT INTO queues SELECT 'vip', 'VIP', skills, priority, ring_s, max_wait_s, sl_target_s, wrapup_s, hours, tz, "
                   "changed_by, changed_at FROM queues")
    assert s.queue_for("mortgages", routing_queue(NEW, "mortgages")).qid == "vip"
    assert s.queue_for("plain", routing_queue(NEW, "plain")).qid == "general"
    assert s.queue_for("mortgages", "no-such-queue").qid == "general"
    assert routing_queue(NEW, "nobody") is None and routing_queue({}, "mortgages") is None


def test_model_roles_come_from_the_definitions():
    assert roles.names() == frozenset(seed_bodies()) and roles.names()
    assert all(roles.role_names_valid(f"voice.{a}") for a in roles.names())
    assert not roles.role_names_valid("voice.No-body")


def test_a_definition_agent_with_its_own_voice_role_is_not_refused_by_the_prompt_gate():
    p = Providers(load_config(), env={})
    assert p.startup_check(["voice"], agents=sorted(roles.names())).failed() == {}


def test_the_audit_ref_is_written_for_any_pinned_agent():
    assert agent_ref(NEW, "mortgages") == "agent:mortgages" and agent_ref(NEW, "nobody") is None


def test_call_state_queues_a_call_where_the_pinned_entry_agent_says(tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    shutil.copytree(SEED_ROOT, seed)
    f = seed / "agent" / "front_door.json"
    body = json.loads(f.read_text())
    body["routing"] = {**json.loads((seed / "agent" / "general_help.json").read_text())["routing"], "menu": "the main menu", "queue": "vip"}
    f.write_text(json.dumps(body))
    w = World(tmp_path, monkeypatch, studio_snapshot=seed_snapshot(seed))
    eng = w.app.state.escalation
    with eng.store.tx():  # a write belongs in a transaction (Postgres refuses it outside one)
        eng.store.ensure_queue(replace(eng.store.queues()[0], qid="vip", name="VIP"))
    r = w.c.post("/calls", json={"line": "main"})
    assert r.status_code == 200, r.text
    call = r.json()["call_id"]
    w.ready()
    eng.trigger(call, "front_door", "caller_request", "asked_for_person")
    assert eng.store.open_escalation_of(call).qid == "vip"
