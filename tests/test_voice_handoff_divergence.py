"""The worker and call-state agree on which handoffs a step allows. No model, no network: the real call-state
in process (tests/session_harness.py)."""
import shutil
from types import SimpleNamespace

from session_harness import harness

from synapse.flow import lines as flow_lines, store
from synapse.studio.load_agent import load_agent
from synapse.workers.base import SynapseAgent


def product_line(tmp, version="v001"):
    root = tmp / "flows_product"
    shutil.copytree(store.FLOWS_ROOT, root)
    flow_lines.bind("main", "product_line", version, number=None, label="Main line", exposure="public", approval=None,
                    actor="tester", channel="shell", root=root)
    return root


def engineless(tmp_path):
    """A worker with no flow engine (it did not start) on a line whose front lists only products_loans."""
    h = harness(tmp_path, verified=True, flows_root=product_line(tmp_path))
    asked = []
    plain = h._real_client.request_handoff

    async def spy(to, reason=None):
        asked.append(to)
        return await plain(to, reason)
    h.deps.client.request_handoff = spy
    ctx = SimpleNamespace(userdata=h.deps, session=h.session, speech_handle=SimpleNamespace(interrupted=False))
    return h, ctx, asked


def test_engineless_transfer_the_pinned_step_does_not_list_is_refused_by_the_worker_without_a_service_call(tmp_path):
    h, ctx, asked = engineless(tmp_path)
    load_agent("lost_card")  # an unloaded target is refused as unknown, before the step check
    assert h.runner.run(h.session.current_agent.transfer(ctx, "lost_card")) == "No such agent at this step. The teams you can transfer to here: products_loans."
    assert asked == []


def test_engineless_transfer_the_pinned_step_lists_still_goes_through(tmp_path):
    h, ctx, asked = engineless(tmp_path)
    assert isinstance(h.runner.run(h.session.current_agent.transfer(ctx, "products_loans")), SynapseAgent)
    assert asked == ["products_loans"]


def test_the_step_guard_offers_request_human_on_an_agent_step_and_not_on_a_confirmation():
    from synapse.workers.flow_engine import PositionView
    view = {"line": "main", "flow": "person_line", "version": "v001", "sha256": "ab" * 32, "step": "front", "type": "agent",
            "deadline_in": 1.0, "turns": 0, "seq": 0, "effects_done": True, "path": []}
    graph = {"nodes": [{"id": "front", "type": "agent", "agent": "front_door", "tools": []}], "edges": [{"from": "front", "event": "handoff_human", "to": "human"}]}
    assert "request_human" in PositionView.from_view(view, graph).tool_names
    assert "request_human" not in PositionView.from_view({**view, "type": "confirm"}, graph).tool_names
