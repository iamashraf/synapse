"""Call-state allows a connector tool call only on a flow step that lists the tool: no flow, or another step, is refused
before the per-call cap is spent, and the worker audits the refusal under its own reason."""

from session_harness import lost_card_harness
from test_connector_tools import active_crm, audit_rows, connector_flows
from synapse.workers import connector_tools

TOOL = "lookup_crm"


def gate(h):
    return h.runner.run(h._real_client.connector_call(TOOL, "strong_verified"))


def call(h):
    return h.app.state.calls[h.call_id]


def refusals(h):
    return [r for r in h.audit() if r["action"] == "tool.connector_call" and r["outcome"] == "refused"]


def on_flow(tmp_path, monkeypatch):
    active_crm(tmp_path / "a", monkeypatch)  # registered and active: only the flow gate is left to refuse
    return lost_card_harness(tmp_path / "h", flows_root=connector_flows(tmp_path))


def test_a_call_with_no_flow_is_refused_and_the_cap_is_not_spent(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    call(h)["flow"] = None  # what call-state does with a flow part that fails verification
    assert gate(h) == {"refused": "no flow"}
    assert refusals(h)[-1]["reason"] == "no flow" and call(h).get("connector_calls", 0) == 0


def test_a_step_that_does_not_list_the_tool_is_refused(tmp_path, monkeypatch):
    active_crm(tmp_path / "a", monkeypatch)
    h = lost_card_harness(tmp_path / "h")  # main_line v001: no step lists lookup_crm
    assert gate(h) == {"refused": "not in step"}
    assert refusals(h)[-1]["reason"] == "not in step" and call(h).get("connector_calls", 0) == 0


def test_a_confirm_step_is_refused(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    call(h)["flow"]["pos"]["step"] = "freeze_confirm"  # not an agent step: no model tools there
    assert gate(h) == {"refused": "not in step"}


def test_a_step_that_lists_the_tool_is_allowed_and_counted(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    assert gate(h) == {"ok": True} and call(h)["connector_calls"] == 1


def test_the_worker_audits_each_refusal_under_its_own_reason(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    rt = connector_tools.from_env(client=h._real_client)
    call(h)["flow"]["pos"]["step"] = "freeze_confirm"
    assert h.runner.run(rt.call(TOOL, h.call_id, {"cid": "C1001"})) == "That tool is not available."
    call(h)["flow"] = None
    assert h.runner.run(rt.call(TOOL, h.call_id, {"cid": "C1001"})) == "That tool is not available."
    assert [r["reason"] for r in audit_rows(tmp_path / "a")[-2:]] == ["tool_not_in_step", "tool_no_flow"] and not [r for r in audit_rows(tmp_path / "a") if r["reason"] == "tool_ok"]


def test_on_the_flow_engine_a_listed_tool_is_offered_allowed_and_fetched(tmp_path, monkeypatch):
    # the whole path: the step guard passes the listed tool, the agent offers it, call-state checks its own position, the CRM is hit
    from fake_llm import call as asks, say
    from session_harness import harness
    from test_connector_tools import BODY
    from synapse.guard import mask_display
    from synapse.workers.common import safe_tool_result
    w = active_crm(tmp_path / "a", monkeypatch)
    result = safe_tool_result(mask_display(BODY))
    h = harness(tmp_path / "h", engine=True, verified=True, flows_root=connector_flows(tmp_path),
                responses=[asks("who", TOOL, cid="C1001"), say(result, "gold")])
    h.run("who")
    assert TOOL in h.fake.tools[0] and h.tool_outputs() == [result] and w.hits == ["/customers/C1001"]
    assert audit_rows(tmp_path / "a")[-1]["reason"] == "tool_ok"
