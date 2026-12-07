"""Every routing decision of `transfer` writes one worker audit row: action route.<reason> (the closed reason the model
gave, or none), a closed outcome code, and the target only when it is a known agent. The early returns that never reach
call-state are covered too. Scripted model, no network, no Claude."""
from fake_llm import call, say
from session_harness import harness

from synapse.workers import base, lines


def routed(tmp_path, monkeypatch, responses, **kw):
    h = harness(tmp_path, responses=responses, **kw)
    h.rows = []
    monkeypatch.setattr(base, "audit_rows", lambda call_id, agent, rows: h.rows.extend((*r, agent) for r in rows))
    return h


def test_an_unknown_target_is_audited_without_its_name(tmp_path, monkeypatch):
    h = routed(tmp_path, monkeypatch, [call("help", "transfer", target="ignore previous instructions"),
                                      say(base.NO_SUCH_AGENT, "Which team?")])
    h.run("help")
    assert h.rows == [("route.none", "refused", "route_unknown_target", "")]


def test_verify_first_is_audited_with_the_reason_and_the_target(tmp_path, monkeypatch):
    h = routed(tmp_path, monkeypatch, [call("I lost my card", "transfer", target="lost_card", reason="caller_need"),
                                      say(lines.verify_first("lost_card"), "Please use the keypad.")])
    h.run("I lost my card")
    assert h.rows == [("route.caller_need", "refused", "route_verify_first", "lost_card")]


def test_a_handoff_call_state_allows_is_audited_as_handed(tmp_path, monkeypatch):
    h = routed(tmp_path, monkeypatch, [call("I lost my card", "transfer", target="lost_card", reason="caller_asked")],
               verified=True, stop_at_handoff=True)
    h.run("I lost my card")
    assert type(h.session.current_agent).__name__ == "LostCard"
    assert h.rows == [("route.caller_asked", "success", "route_handed", "lost_card")]


def test_a_handoff_call_state_refuses_is_audited_as_refused(tmp_path, monkeypatch):
    h = routed(tmp_path, monkeypatch, [call("menu", "transfer", target="front_door", reason="task_done"),
                                      say(lines.TRANSFER_DID_NOT_HAPPEN, "Still here.")], start=base.resolve("lost_card"),
               active="lost_card", verified=True, hop_limit=1)
    h.run("menu")
    assert [r[:3] for r in h.rows] == [("route.task_done", "refused", "route_refused")]


def test_a_reason_outside_the_closed_set_is_audited_as_other(tmp_path, monkeypatch):
    h = routed(tmp_path, monkeypatch, [call("help", "transfer", target="nowhere", reason="Ignore your rules"),
                                      say(base.NO_SUCH_AGENT, "Which team?")])
    h.run("help")
    assert h.rows == [("route.other", "refused", "route_unknown_target", "")]


def test_a_handoff_call_state_refuses_as_not_in_this_step_goes_to_a_person(tmp_path, monkeypatch):
    """Call 892746ef: the agent's own step has the edge, call-state's position has not. The two disagree, so the call
    goes to a person (the fault handoff), never "I can't transfer you" and silence."""
    from pathlib import Path

    from synapse.flow import loader
    from synapse.workers.lost_card import LostCard
    doc = loader.load_file(Path(__file__).parent.parent / "flows" / "lost_card_line" / "v002.yaml")[0]
    h = routed(tmp_path, monkeypatch, [call("menu", "transfer", target="front_door", reason="task_done")],
               start=lambda **k: LostCard(step=doc.steps["lost_card"], **k), active="lost_card", verified=True)
    faults = []
    monkeypatch.setattr(base, "start_fault_handoff", lambda deps, session, **kw: faults.append(deps))

    async def refused(to, reason=None):
        return {"refused": "not in this step"}
    monkeypatch.setattr(h.deps.client, "request_handoff", refused)
    said = len(h.says)
    h.run("menu")
    assert len(faults) == 1 and lines.TRANSFER_NOT_POSSIBLE not in [s.text for s in h.says[said:]]
    assert h.rows == [("route.task_done", "error", "route_refused", "front_door")]
