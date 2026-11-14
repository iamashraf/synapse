"""person_line (demo-2 A3 chat, K4 call): the escalate step reached by a handoff_human edge, behind ESCALATION_HUMANS."""
from types import SimpleNamespace

import pytest

from flow_registry_fixtures import v002_flows
from synapse.flow import lines, machine
from synapse.flow.loader import load_file
from synapse.flow.validate import validate
from synapse.workers.base import SynapseAgent  # noqa: F401  (import check: the worker side loads)
from synapse.workers.front_door import FrontDoor
from tests.test_staff_escalation import World

PATH = "flows/person_line/v001.yaml"


def doc():
    return load_file(__import__("pathlib").Path(PATH))[0]


def test_loads_and_validates():
    assert validate(doc()).issues == ()


def test_handoff_human_reaches_the_escalate_step():
    d = doc()
    pos = machine.apply(d, machine.start(d, 0.0), "handoff_human", 1.0)
    assert d.steps[pos.step].type == "escalate"


def test_handoff_human_must_lead_to_an_escalate_step():
    from synapse.flow.loader import load_text
    text = open(PATH).read().replace("handoff_human: human", "handoff_human: bye")
    assert "handoff_human_target_wrong" in {i.code for i in validate(load_text(text, fmt="yaml")).issues}


def test_it_grants_no_bank_tool_and_no_verification():
    assert all(s.tools == [] for s in doc().steps.values() if s.type == "agent")


def test_every_flow_step_is_published_and_gated():
    from synapse.flow import store
    v = store.load_registry().flows["person_line"].versions["v001"]
    assert v.state == "active" and v.gate["ok"]


# ---- call-state: the flag gate ----

def flows_with_person_line(tmp_path):
    root = v002_flows(tmp_path)
    lines.bind("main", "person_line", "v001", number=None, label="Main line", exposure="public", approval=None,
               actor="t", channel="shell", root=root)
    return root


def new_call(w, channel="voice"):
    cid = w.c.post("/calls", json={"channel": channel}).json()["call_id"]
    return cid, {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}


def step_of(w, cid):
    return w.app.state.calls[cid]["flow"]["pos"]["step"]


def ask(w, cid, h):
    return w.c.post(f"/calls/{cid}/escalate", headers=h, json={"trigger": "caller_request", "reason": "asked_for_person"})


@pytest.mark.parametrize("channel", ["voice", "chat"])
def test_flag_on_asking_for_a_person_queues_it_and_reaches_the_escalate_step(tmp_path, monkeypatch, channel):
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    w.ready()
    cid, h = new_call(w, channel)
    assert step_of(w, cid) == "front"
    r = ask(w, cid, h)
    assert r.status_code == 200 and r.json()["state"] in ("queued", "offered"), r.text
    assert step_of(w, cid) == "human"
    assert w.app.state.escalation.store.open_escalation_of(cid) is not None
    acts = [(x.get("action"), x.get("outcome")) for x in w.rows() if x.get("id", x.get("call_id")) == cid]
    assert ("flow", "enter") in acts and any("escalat" in str(a) for a, _ in acts)


def test_flag_off_there_is_no_escalation_and_the_flow_stays(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, humans=False, flows_root=flows_with_person_line(tmp_path))
    cid, h = new_call(w)
    assert ask(w, cid, h).status_code in (404, 405)
    assert step_of(w, cid) == "front" and not hasattr(w.app.state, "escalation")


def test_nobody_free_leaves_the_caller_with_the_agent(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    cid, h = new_call(w)  # nobody signed in: the escalation is unstaffed at once
    r = ask(w, cid, h)
    assert r.status_code == 200 and r.json()["mode"] == "active" and step_of(w, cid) == "front"


# ---- worker: the fixed fallback line ----

def test_step_with_a_human_edge_has_the_request_human_tool_even_with_the_flag_off():
    step = doc().steps["front"]
    agent = FrontDoor(step=step, humans=False)
    ids = {t.id for t in agent._step_tools(step)}
    assert "request_human" in ids and "transfer" not in ids


def test_a_step_without_the_edge_has_no_human_tool():
    from synapse.flow.loader import load_file as lf
    d = lf(__import__("pathlib").Path("flows/lost_card_line/v002.yaml"))[0]
    assert "request_human" not in {t.id for t in FrontDoor(step=d.steps["front"])._step_tools(d.steps["front"])}


def test_flag_off_request_human_says_a_person_is_unavailable_and_offers_to_continue():
    import asyncio
    from livekit.agents import StopResponse
    from synapse.workers.escalation_lines import escalation_line
    from synapse.workers.human import make_request_human_tool
    said = []

    class Client:
        async def escalate(self, *a):
            raise RuntimeError("404")  # the route is absent with the flag off

    ag = SimpleNamespace(_claim=None, _claim_turn=lambda k: True)
    ctx = SimpleNamespace(userdata=SimpleNamespace(client=Client(), pump=None), session=SimpleNamespace(say=said.append, current_agent=ag))
    with pytest.raises(StopResponse):
        asyncio.run(make_request_human_tool()(ctx, reason="asked_for_person"))
    assert said == [escalation_line("unavailable")]
    assert "keep helping" in said[0] and not any(c.isdigit() for c in said[0])
