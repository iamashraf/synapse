import pytest

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import add, roots
from synapse.flow import gate, simulate, store
from synapse.flow.store import FlowRegistryError
from seeded import CATALOGUE, without


@pytest.fixture
def rp(tmp_path):
    root, prompts = roots(tmp_path)
    add(root, prompts)
    return root, prompts


def codes(result):
    return {i.code for i in result.issues}


def test_gate_ok_for_example(rp):
    root, prompts = rp
    result = gate.run("lost_card_line", "v001", CATALOGUE, root=root)
    assert result.ok and result.issues == []
    assert result.walk.edges == result.walk.edges_covered == 12


def test_gate_fails_on_validation_issue(rp, monkeypatch):
    from synapse.studio import catalogue
    root, prompts = rp
    monkeypatch.setattr(catalogue, "READ_ONLY", catalogue.READ_ONLY | {"request_freeze", "confirm_freeze", "freeze_card"})
    result = gate.run("lost_card_line", "v001", CATALOGUE, root=root)
    assert not result.ok and "confirm_target_wrong" in codes(result)
    assert gate.reasons_for(result.issues) == ("validation_failed",)


def test_gate_fails_when_an_agent_is_not_active_in_the_studio(rp):
    root, prompts = rp
    result = gate.run("lost_card_line", "v001", without("lost_card"), root=root)
    assert not result.ok and "unknown_agent" in codes(result)
    assert gate.reasons_for(result.issues)[0] == "agent_not_active"


def test_gate_returns_the_active_agents_it_names(rp):
    root, prompts = rp
    assert gate.run("lost_card_line", "v001", CATALOGUE, root=root).agents == ["front_door", "lost_card"]


def test_gate_fails_when_edge_has_no_witness(rp, monkeypatch):
    root, prompts = rp
    real = simulate.walk
    monkeypatch.setattr(simulate, "walk", lambda d, c: simulate.WalkResult(real(d, c).edges, 10, []))
    result = gate.run("lost_card_line", "v001", CATALOGUE, root=root)
    assert not result.ok and "edge_not_covered" in codes(result)
    assert gate.reasons_for(result.issues) == ("walk_failed",)


def test_gate_fails_on_walk_issues(rp, monkeypatch):
    from synapse.flow.validate import Issue
    root, prompts = rp
    real = simulate.walk
    monkeypatch.setattr(simulate, "walk", lambda d, c: simulate.WalkResult(real(d, c).edges, real(d, c).edges,
                                                                          [Issue("edge_unreachable", "front", "x")]))
    assert not gate.run("lost_card_line", "v001", CATALOGUE, root=root).ok


def test_gate_recomputes_not_reads_stored_result(rp):
    root, prompts = rp
    store.publish("lost_card_line", "v001", actor="t", channel="shell", approval=None, reason="r", root=root, cat=CATALOGUE)
    assert gate.run("lost_card_line", "v001", CATALOGUE, root=root).ok
    assert store.read("lost_card_line", "v001", root).flow == "lost_card_line"
    assert not gate.run("lost_card_line", "v001", without("lost_card"), root=root).ok


def test_gate_refuses_a_file_that_changed(rp):
    root, prompts = rp
    path = root / "lost_card_line" / "v001.yaml"
    path.write_text(path.read_text() + "# edited\n")
    with pytest.raises(FlowRegistryError):
        gate.run("lost_card_line", "v001", CATALOGUE, root=root)


def test_gate_has_no_path_cap(tmp_path, monkeypatch):
    n = 30
    steps = "\n".join(f"  s{i}: {{type: say, line: GREETING, timeout_s: 5, on: {{ok: s{i + 1}, timeout: s{min(i + 2, n)}}}}}"
                      for i in range(n))
    text = f"schema: 1\nflow: lost_card_line\nstart: s0\nsteps:\n{steps}\n  s{n}: {{type: end}}\n"
    root, prompts = roots(tmp_path)
    add(root, prompts, text)
    monkeypatch.setattr(simulate, "all_paths", lambda *a, **k: pytest.fail("the gate must not enumerate paths"))
    result = gate.run("lost_card_line", "v001", CATALOGUE, root=root)
    assert result.ok and result.walk.edges == 2 * n


def test_gate_does_not_walk_a_flow_whose_structure_failed(rp, monkeypatch):
    from synapse.studio import catalogue
    root, prompts = rp
    monkeypatch.setattr(catalogue, "READ_ONLY", catalogue.READ_ONLY | {"request_freeze", "confirm_freeze", "freeze_card"})
    monkeypatch.setattr(simulate, "walk", lambda d, c: pytest.fail("walked an unsound flow"))
    assert "confirm_target_wrong" in codes(gate.run("lost_card_line", "v001", CATALOGUE, root=root))


@pytest.mark.parametrize("seen, shown", [("machine", "machine"), (None, "unset")])
def test_graph_engine_off_refusal_names_the_value_it_saw(monkeypatch, seen, shown):
    if seen is None:
        monkeypatch.delenv("FLOW_EXEC", raising=False)
    else:
        monkeypatch.setenv("FLOW_EXEC", seen)
    assert gate.graph_engine_off_text().endswith(f"(seen: {shown})")


def test_gate_refuses_a_v1_flow_that_fails_only_in_the_hosted_shape(rp, monkeypatch):
    from synapse.workers import flow_graph
    root, prompts = rp
    def broken(step):
        raise RuntimeError("hosted shape only")
    monkeypatch.setattr(flow_graph, "hosted_waiting", broken)
    result = gate.run("lost_card_line", "v001", CATALOGUE, root=root)
    assert not result.ok and codes(result) == {"compile_failed"}
    assert gate.reasons_for(result.issues) == ("compile_failed",)
