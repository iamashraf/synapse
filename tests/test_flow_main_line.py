"""main_line v001: the front door and every specialist as steps, published but not bound in the committed flows."""
import shutil

from flow_registry_fixtures import head_flows
from session_harness import harness, main_line_flows
from synapse import specialists
from synapse.flow import gate, lines, simulate, store
from synapse.flow.__main__ import main as flow_cli
from synapse.flow.catalogue import DEFAULT
from synapse.flow.model import AgentStep

FLOWS = head_flows()  # the committed data at HEAD, not the working copy


def run(h, coro):
    return h.runner.run(coro)


def go(h, to):
    """Ask for the handoff and, when allowed, commit it as the arriving agent does."""
    r = run(h, h._real_client.request_handoff(to))
    if r == {"allowed": True}:
        run(h, h._real_client.mark_joined(to))
    return r


def test_main_line_validates_and_is_published():
    doc = store.read("main_line", "v004", FLOWS)
    walked = simulate.walk(doc, DEFAULT)
    assert walked.issues == [] and walked.edges == walked.edges_covered
    result = gate.run("main_line", "v004", root=FLOWS)
    assert result.ok, result.issues
    assert store.load_registry(FLOWS).flows["main_line"].versions["v004"].state == "active"
    assert store.verify_audit(FLOWS) == store.audit_head(FLOWS)


def test_every_specialist_is_a_step_of_main_line():
    doc = store.read("main_line", "v004", FLOWS)
    agents = {s.agent for s in doc.steps.values() if isinstance(s, AgentStep)}
    assert agents - {specialists.FRONT_DOOR} == specialists.names()


def test_handoff_to_each_specialist_allowed_on_main_line(tmp_path):
    h = harness(tmp_path, verified=True, flows_root=main_line_flows(), hop_limit=2)
    assert go(h, "products_loans") == {"allowed": True}
    assert go(h, "lost_card") == {"allowed": True}
    assert h.record()["hops"] == 2
    assert "refused" in run(h, h._real_client.request_handoff("front_door"))  # the hop limit still holds
    h2 = harness(tmp_path / "b", verified=True, flows_root=main_line_flows())
    for to in ("general_help", "front_door", "lost_card", "front_door", "products_loans"):
        assert go(h2, to) == {"allowed": True}, to


def test_real_main_line_is_bound_to_main_line_v004():  # coordinator ruling on integration-3: one bind row, not on the live stack
    got = lines.resolve_line(None, root=FLOWS)
    assert (got.flow, got.version) == ("main_line", "v004")


def test_undeclared_handoff_target_is_still_refused_on_a_pinned_call(tmp_path):
    h = harness(tmp_path, verified=True, flows_root=_pinned(tmp_path / "pinned", "lost_card_line"))
    before = h.record()["hops"]
    assert run(h, h._real_client.request_handoff("products_loans")) == {"refused": "not in this step"}
    assert h.app.state.calls[h.call_id]["pending_handoff"] is None and h.record()["hops"] == before
    # main_line with a front step that declares only lost_card
    root = _pinned(tmp_path / "narrow", "main_line")
    text = (FLOWS / "main_line" / "v001.yaml").read_text()
    narrow = text.replace("handoff_lost_card: lost_card, handoff_products_loans: products_loans, handoff_general_help: general_help, timeout",
                          "handoff_lost_card: lost_card, timeout", 1).replace(
        "lines: {handoff_lost_card: TRANSFER_LINE, handoff_products_loans: TRANSFER_LINE, handoff_general_help: TRANSFER_LINE}",
        "lines: {handoff_lost_card: TRANSFER_LINE}", 1).replace("flow: main_line", "flow: narrow_line")
    assert narrow != text
    f = tmp_path / "narrow.yaml"
    f.write_text(narrow)
    assert flow_cli(["add", "narrow_line", str(f)], root=root) == 0
    assert flow_cli(["publish", "narrow_line", "v001", "--reason", "test"], root=root) == 0
    lines.bind("main", "narrow_line", "v001", number=None, label="Main line", exposure="public", approval=None,
               actor="tester", channel="shell", root=root)
    h = harness(tmp_path / "h2", verified=True, flows_root=root)
    assert run(h, h._real_client.request_handoff("general_help")) == {"refused": "not in this step"}
    assert h.app.state.calls[h.call_id]["pending_handoff"] is None and h.record()["hops"] == 0
    assert go(h, "lost_card") == {"allowed": True}


def _pinned(root, flow):
    """A temp copy of flows/ with `main` bound to <flow>@v001."""
    shutil.copytree(FLOWS, root)
    lines.bind("main", flow, "v001", number=None, label="Main line", exposure="public", approval=None,
               actor="tester", channel="shell", root=root)
    return root
