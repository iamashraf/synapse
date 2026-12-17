"""Consent first: a tool result over its route_above offers the caller a person. The flow's over_limit edge to an escalate
step is taken only on their yes (request_human), or after no answer twice; a no keeps the call with the agent."""
import pytest
from fastapi.testclient import TestClient

from synapse.callstate import flowstate
from synapse.callstate.explain import read_call_explain
from synapse.flow import loader
from tests.peer import Peer
from tests.test_flow_person_line import ask, flows_with_person_line, new_call, step_of
from tests.test_staff_escalation import ORIGIN, World


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def world(tmp_path, monkeypatch):
    clock = Clock()
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path), clock=clock)
    w.clock = clock
    w.ready()
    return w


def call_with_over_limit(w, channel="voice", both=False):
    """person_line's front step with an over_limit edge to its escalate step (and, with `both`, its handoff_human edge too)."""
    cid, h = new_call(w, channel)
    if channel == "voice":  # the flow routes take the caller's sid on a voice call
        h = {**h, "X-Caller-Sid": "PA_first"}
        assert w.c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=h).status_code == 200
    part = w.app.state.calls[cid]["flow"]
    on = part["doc"]["steps"]["front"]["on"]
    on["over_limit"] = on["handoff_human"] if both else on.pop("handoff_human")
    part["sha256"] = loader.sha256(flowstate.doc_of(part))
    return cid, h


def over_limit(w, cid):
    mcp = TestClient(Peer(w.app, "mcp"), base_url=ORIGIN)
    r = mcp.post(f"/calls/{cid}/tool-event", json={"tool": "refund_quote", "version": "v001", "outcome": "over_limit", "latency_ms": 5})
    assert r.status_code == 204, r.text


def flow(w, cid, h):
    return w.c.get(f"/calls/{cid}/flow", headers=h).json()


def event(w, cid, h, name="timeout", away=False):
    v = flow(w, cid, h)
    return w.c.post(f"/calls/{cid}/flow/event", headers=h, json={"event": name, "from_step": v["step"], "seq": v["seq"], "away": away})


def offer_said(w, cid, h, offered=True):
    """A reply on the front step; `offered`: the caller heard the offer of a person code says at its end."""
    body = {"step": "front", "interrupted": False, "chars": 40, "offered": offered}
    assert w.c.post(f"/calls/{cid}/flow/spoken", headers=h, json=body).status_code == 200


def turn(w, cid, h):
    assert w.c.post(f"/calls/{cid}/flow/turn", headers=h).status_code == 200


def part_of(w, cid):
    return w.app.state.calls[cid]["flow"]


@pytest.mark.parametrize("channel", ["voice", "chat"])
def test_the_result_offers_a_person_and_the_yes_takes_the_over_limit_edge(world, channel):
    cid, h = call_with_over_limit(world, channel)
    over_limit(world, cid)
    assert step_of(world, cid) == "front" and flowstate.offer(part_of(world, cid)) is not None  # nobody queued yet
    assert world.app.state.escalation.store.open_escalation_of(cid) is None
    offer_said(world, cid, h)
    turn(world, cid, h)  # the caller's yes: the model calls request_human
    assert ask(world, cid, h).status_code == 200
    part = part_of(world, cid)
    assert part["pos"]["step"] == "human" and part["trace"][-1]["event"] == "over_limit"
    assert part["resume"]["step"] == "front" and "offer" not in part
    assert world.app.state.escalation.store.open_escalation_of(cid) is not None


def test_the_yes_is_recorded_as_over_limit_so_the_desk_metric_and_explain_agree_with_the_flow_path(world):
    cid, h = call_with_over_limit(world, "chat")
    over_limit(world, cid)
    offer_said(world, cid, h)
    turn(world, cid, h)
    assert ask(world, cid, h).status_code == 200
    e = world.app.state.escalation.store.open_escalation_of(cid)
    assert (e.trigger, e.reason) == ("over_limit", "asked_for_person")  # why: over its limit; the caller's yes
    raised = [r for r in world.rows() if r.get("action") == "escalation.raise"][-1]
    assert raised["trigger"] == "over_limit"
    item = [i for i in read_call_explain(world.audit_path, cid)["items"] if i["action"] == "escalation.raise"][-1]
    assert (item["by"], item["by_kind"]) == ("caller", "caller")


def test_a_request_with_no_offer_stays_caller_request(world):
    cid, h = call_with_over_limit(world, both=True)
    assert ask(world, cid, h).status_code == 200
    assert world.app.state.escalation.store.open_escalation_of(cid).trigger == "caller_request"


def test_a_no_keeps_the_call_with_the_agent_and_its_timeout_is_the_flows_own(world):
    cid, h = call_with_over_limit(world)
    over_limit(world, cid)
    offer_said(world, cid, h)
    turn(world, cid, h)  # "no thanks": no request_human
    assert step_of(world, cid) == "front" and world.app.state.escalation.store.open_escalation_of(cid) is None
    world.clock.t += 1801
    assert flow(world, cid, h)["step"] == "bye"  # answered: the clock takes the step's own timeout edge, nobody is queued
    assert world.app.state.escalation.store.open_escalation_of(cid) is None


def test_no_answer_holds_the_timeout_asks_again_then_a_person(world):
    cid, h = call_with_over_limit(world)
    over_limit(world, cid)
    offer_said(world, cid, h)
    world.clock.t += 1801
    assert flow(world, cid, h)["step"] == "front"  # the clock never ends the call under an open offer
    r = event(world, cid, h)
    assert (r.status_code, r.json()["detail"]) == (409, "offer_pending")  # the worker says the offer again
    assert flow(world, cid, h)["deadline_in"] > 1700  # under a fresh window
    r = event(world, cid, h, away=True)  # a voice caller still silent after it
    assert (r.status_code, r.json()["detail"]) == (409, "offer_lapsed")
    assert step_of(world, cid) == "front"
    r = world.c.post(f"/calls/{cid}/escalate", headers=h, json={"trigger": "flow_step", "reason": "flow"})  # the worker queues a person
    assert r.status_code == 200 and r.json()["mode"] == "waiting"
    part = part_of(world, cid)
    assert part["pos"]["step"] == "human" and part["trace"][-1]["event"] == "over_limit" and part["resume"]["step"] == "front"


def test_a_cancel_returns_the_call_to_the_agent_step(world):
    cid, h = call_with_over_limit(world)
    over_limit(world, cid)
    assert ask(world, cid, h).status_code == 200 and step_of(world, cid) == "human"
    assert world.c.post(f"/calls/{cid}/escalation/cancel", headers=h).status_code == 200
    v = flow(world, cid, h)
    assert v["step"] == "front" and v["path"][-1]["event"] == "resume"  # never stranded on the escalate step
    turn(world, cid, h)
    assert step_of(world, cid) == "front"


def test_a_guard_escalation_is_no_consent_and_takes_handoff_human(world):
    cid, h = call_with_over_limit(world, both=True)
    over_limit(world, cid)
    r = world.c.post(f"/calls/{cid}/escalate", headers=h, json={"trigger": "ai_flag", "reason": "cannot_help"})
    assert r.status_code == 200
    assert part_of(world, cid)["trace"][-1]["event"] == "handoff_human"


def test_a_request_with_no_offer_takes_handoff_human_not_over_limit(world):
    cid, h = call_with_over_limit(world, both=True)
    assert ask(world, cid, h).status_code == 200
    assert part_of(world, cid)["trace"][-1]["event"] == "handoff_human"


def test_an_offer_left_by_an_earlier_position_is_gone(world):
    cid, h = call_with_over_limit(world, both=True)
    over_limit(world, cid)
    part = part_of(world, cid)
    part["pos"]["transitions"] += 1  # the position moved since
    assert flowstate.offer(part) is None and not flowstate.offer_open(part)


def test_a_step_with_an_over_limit_edge_has_the_request_human_tool_even_with_the_flag_off():
    from seed_agents import FrontDoor
    from tests.test_flow_person_line import doc
    step = doc().steps["front"].model_copy(update={"on": {"over_limit": "human", "timeout": "bye", "max_turns": "bye"}})
    assert "request_human" in {t.id for t in FrontDoor(step=step, humans=False)._step_tools(step)}


def test_a_person_queued_by_anything_spends_the_offer_so_a_hand_back_never_asks_again(world):
    cid, h = call_with_over_limit(world)  # over_limit only: a guard escalation queues without moving the flow
    over_limit(world, cid)
    offer_said(world, cid, h)
    r = world.c.post(f"/calls/{cid}/escalate", headers=h, json={"trigger": "ai_flag", "reason": "cannot_help"})
    assert r.status_code == 200 and step_of(world, cid) == "front" and flowstate.offer(part_of(world, cid)) is None
    assert world.c.post(f"/calls/{cid}/escalation/cancel", headers=h).status_code == 200
    world.clock.t += 1801
    assert flow(world, cid, h)["step"] == "bye"  # the step's own timeout, no offer held


def test_the_held_timeout_is_audited_as_an_unanswered_offer(world):
    cid, h = call_with_over_limit(world)
    over_limit(world, cid)
    event(world, cid, h)
    assert ("flow", "refused", "offer of a person unanswered") in [(r.get("action"), r.get("outcome"), r.get("reason")) for r in world.rows()]


def test_a_reply_that_lost_the_offer_never_marks_it_heard_so_a_turn_is_no_answer(world):
    """Calls 946318d2, cc793cb6: the reply sentence cap dropped the offer. A turn after a reply without it answers nothing:
    silence still asks again, then queues a person."""
    cid, h = call_with_over_limit(world)
    over_limit(world, cid)
    offer_said(world, cid, h, offered=False)
    turn(world, cid, h)
    assert flowstate.offer_open(part_of(world, cid)) and not flowstate.offer(part_of(world, cid))["spoken"]
    r = event(world, cid, h)
    assert (r.status_code, r.json()["detail"]) == (409, "offer_pending")


def test_a_tool_faults_offer_heard_opens_one_and_silence_asks_again_then_queues(world):
    """Call 28ace04b: the tool-unavailable line with the offer of a person, then silence. Heard, it opens an offer: the
    timeout is held, the offer said again keeps its count, and the next lapse queues a person, never the end."""
    cid, h = call_with_over_limit(world, both=True)
    offer_said(world, cid, h)
    o = flowstate.offer(part_of(world, cid))
    assert o is not None and o["spoken"] and not o["over_limit"]
    world.clock.t += 1801
    assert flow(world, cid, h)["step"] == "front"
    r = event(world, cid, h)
    assert (r.status_code, r.json()["detail"]) == (409, "offer_pending")
    offer_said(world, cid, h)  # the worker said it again: no new count
    r = event(world, cid, h, away=True)
    assert (r.status_code, r.json()["detail"]) == (409, "offer_lapsed")
    r = world.c.post(f"/calls/{cid}/escalate", headers=h, json={"trigger": "flow_step", "reason": "flow"})
    assert r.status_code == 200 and r.json()["mode"] == "waiting"
    assert part_of(world, cid)["trace"][-1]["event"] == "handoff_human"  # not over_limit: no result crossed a limit


def test_a_no_to_a_tool_faults_offer_never_queues(world):
    cid, h = call_with_over_limit(world, both=True)
    offer_said(world, cid, h)
    turn(world, cid, h)  # "no thanks"
    world.clock.t += 1801
    assert flow(world, cid, h)["step"] == "bye" and world.app.state.escalation.store.open_escalation_of(cid) is None


def test_a_tool_faults_yes_takes_handoff_human_not_over_limit(world):
    cid, h = call_with_over_limit(world, both=True)
    offer_said(world, cid, h)
    turn(world, cid, h)
    assert ask(world, cid, h).status_code == 200
    assert part_of(world, cid)["trace"][-1]["event"] == "handoff_human"


@pytest.mark.parametrize("cap", [1, 5])
def test_the_offer_after_an_over_limit_result_is_said_by_code_after_the_reply_and_never_capped(tmp_path, cap):
    """Calls 946318d2, cc793cb6: the reply sentence cap dropped the model's own offer. Code says it after the checks."""
    from fake_llm import say
    from session_harness import harness
    from synapse.guard.profile import MaxSentencesCheck
    from synapse.workers import lines
    h = harness(tmp_path, responses=[say("hello", "I found your order. It shows a damaged mug.")])
    h.session.current_agent.make_checks = lambda: [MaxSentencesCheck(cap)]
    h.deps.offer_due = True
    h.run("hello")
    spoken = [i.text_content for i in h.session.history.items if i.type == "message" and i.role == "assistant"][-1]
    assert spoken.endswith(lines.HUMAN_OFFER) and spoken.count(lines.HUMAN_OFFER) == 1 and ("damaged" in spoken) is (cap > 1)
    assert not h.deps.offer_due and h.deps.offer_said  # once only; the flow hears of it when it has played


@pytest.mark.parametrize("cap", [None, 1])
def test_the_models_own_offer_after_an_over_limit_result_is_dropped_so_the_caller_hears_one(tmp_path, cap):
    """Call ca9a07fb: told not to, the model asked anyway and code's offer followed it: two offers. Only code's is said,
    and a sentence cap never spends itself on the dropped one."""
    from fake_llm import say
    from session_harness import harness
    from synapse.guard.profile import MaxSentencesCheck
    from synapse.workers import lines
    from synapse.workers.base import SynapseAgent
    h = harness(tmp_path, responses=[say("hello", "Would you like me to connect you with a member of our team? "
                                                  "The refund is over what I can handle. Shall I do that?")])
    agent = h.session.current_agent
    if cap:
        agent.make_checks = lambda: [*SynapseAgent.make_checks(agent), MaxSentencesCheck(cap)]
    h.deps.offer_due = True
    h.run("hello")
    spoken = [i.text_content for i in h.session.history.items if i.type == "message" and i.role == "assistant"][-1]
    assert spoken == f"The refund is over what I can handle.  {lines.HUMAN_OFFER}"
    assert h.deps.offer_said


def test_a_statement_offer_is_dropped_while_an_offer_is_due_and_the_order_facts_stay():
    from synapse.workers.output import CodeSaysOffer, checked_reply
    facts = ("I can't give you the refund amount for order ORD-481, because it's over the limit I'm able to quote. "
             "ORD-481 is a damaged mug. ")
    offer = ("I can't quote it here, but I can help with anything else on this order, or you can ask whether you'd like "
             "a member of our team to look into it.")
    assert checked_reply(facts + offer, [CodeSaysOffer(lambda: True)])[0] == facts
    assert checked_reply(facts + offer, [CodeSaysOffer(lambda: False)])[0] == facts + offer


def test_with_no_offer_due_the_models_own_offer_is_said_so_its_yes_reaches_request_human(tmp_path):
    """The model answered from memory, no tool called: its own offer is the only one and is said as it is; a yes is its
    request_human (handoff_human), a no queues nobody (test_a_no_to_a_tool_faults_offer_never_queues)."""
    from fake_llm import say
    from session_harness import harness
    text = "I can't share that amount. Would you like me to connect you with a member of our team?"
    h = harness(tmp_path, responses=[say("hello", text)])
    h.run("hello")
    spoken = [i.text_content for i in h.session.history.items if i.type == "message" and i.role == "assistant"][-1]
    assert spoken == text and not h.deps.offer_said


def test_a_caller_queued_for_a_person_is_never_offered_one_for_an_old_result():
    """The reply after the result called request_human: the offer waiting for the next reply is dropped, so a hand-back
    never says it."""
    from types import SimpleNamespace
    from synapse.workers.waiting import set_mode
    deps = SimpleNamespace(mode="active", waiting_told=False, offer_due=True)
    set_mode(deps, "waiting")
    assert not deps.offer_due
