"""The seed agents as the flows meet them: tests/fixtures/seed stays a copy of seed/sample-bank/studio/ and seed/platform/, the shortcut catalogue equals a
really seeded studio's, every serving flows/ version validates against the seeded studio, and a fresh seeded studio.db
serves main_line in an in-process call."""
import json
import shutil

import pytest

from flow_registry_fixtures import head_flows
from seeded import CATALOGUE, SEED, seeded_db
from synapse.flow import store
from synapse.flow.validate import validate
from synapse.studio import bundle
from synapse.studio.api import staff
from synapse.studio.seed import PLATFORM_ROOT, SEED_ROOT
from synapse.studio.store import Store
from synapse.workers import pinned as worker_pins
from test_studio_wiring import Wired, pinned, start
from scan_roots import scan

SEEDS = {"front_door", "lost_card", "products_loans", "general_help"}


def summary(cat):
    return ({t.name: (t.agents, t.call_actions) for t in cat.tools}, cat.agents, cat.line_ids, cat.runnable_actions, cat.built)


def test_the_fixture_is_a_copy_of_the_seed():
    mine = {p.relative_to(SEED): p.read_bytes() for p in scan(SEED, "*.json", 7)}
    seed = {p.relative_to(SEED_ROOT): p.read_bytes() for p in scan(SEED_ROOT, "*.json", 4)}
    seed |= {p.relative_to(PLATFORM_ROOT): p.read_bytes() for p in scan(PLATFORM_ROOT, "*.json", 3)}
    assert mine == seed


def test_the_shortcut_catalogue_is_the_seeded_studios(tmp_path):
    s = Store(seeded_db(tmp_path / "s.db"))
    try:
        assert summary(bundle.store_activeset(s).to_flow_catalogue()) == summary(CATALOGUE)
        assert {v.name for v in s.all_active() if v.kind == "agent"} == SEEDS
    finally:
        s.close()


def test_every_serving_flows_version_validates_against_the_seeded_studio(tmp_path):
    root = head_flows()
    reg = json.loads((root / "registry.json").read_text())["flows"]
    serving = {(n, v) for n, e in reg.items() for v, x in e["versions"].items() if x["state"] == "active"}
    serving |= {(x["flow"], x["version"]) for x in json.loads((root / "entrypoints.json").read_text())["lines"].values()}
    s = Store(seeded_db(tmp_path / "s.db"))
    try:
        cat = bundle.store_activeset(s).to_flow_catalogue()
    finally:
        s.close()
    assert len(serving) >= 9
    for flow, version in sorted(serving):
        doc = store.read(flow, version, root)
        assert validate(doc, cat, flows=store.active_docs(root)).issues == (), (flow, version)


@pytest.fixture
def main_line(tmp_path, monkeypatch):
    """Wired (a seeded studio and call-state) on a copy of the committed flows/, whose default line is main_line."""
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    w = Wired(tmp_path)
    w.flows = tmp_path / "committed_flows"
    shutil.copytree(head_flows(), w.flows)
    w.publisher.run()
    yield w
    w.env.store.close()


def test_a_fresh_seeded_studio_serves_main_line_in_process(main_line):
    w = main_line
    c = w.callstate()
    r = start(c)
    assert r.status_code == 200, r.text
    f = pinned(w, r)
    assert f["name"] == "main_line" and "seq" not in f["studio"]
    agents = f["studio"]["agents"]
    assert set(agents) == SEEDS == {s["agent"] for s in f["doc"]["steps"].values() if s["type"] == "agent"}
    for name, rec in agents.items():  # the worker accepts each pin: catalogue, hashes and composed prompt all check
        assert rec["version"] == w.env.store.active_version("agent", name).version
        assert worker_pins.build(name, rec).name == name
    call = w.app.state.calls[r.json()["call_id"]]
    assert call["record"].active == "front_door" and call["start_fault"] is False
    cid, token = r.json()["call_id"], call["worker_token"]
    h = {"Authorization": f"Bearer {token}", "X-Caller-Sid": "PA_first"}
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=h).status_code == 200
    assert c.post(f"/calls/{cid}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
                  headers={"X-Keypad-Token": r.json()["keypad_token"]}).status_code == 200
    assert c.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=h).json() == {"allowed": True}
    assert c.post(f"/calls/{cid}/joined?flow=true", json={"agent": "lost_card"}, headers=h).status_code == 200
    assert w.app.state.calls[cid]["record"].active == "lost_card"



@pytest.mark.parametrize("name", ["general_help", "products_loans"])
def test_a_seeded_knowledge_agent_keeps_the_answer_rules(name):
    """The rules products_loans v004 and general_help v005 carried, now in the code-owned cite_passages block: eligibility is
    answered from the passages, a transfer waits for the caller's yes, and a lost or stolen card goes across at once."""
    from seeded import activeset
    from synapse.studio.compose import compose_studio
    a = activeset()
    text = compose_studio(a.agents[name][1], {k: td for k, (_, td) in a.tools.items()}).raw
    for rule in ("When the caller asks whether they qualify or are eligible, explain who can apply from the passages, with "
                 "markers. Eligibility questions are part of your role.",
                 "For lost or stolen cards, call transfer at once. For another team's task, call transfer only after the "
                 "caller agrees to be transferred.",
                 "Every sentence that states a fact ends with the number of the passage it comes from in square brackets"):
        assert rule in text, rule
