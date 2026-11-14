import pytest

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import add, roots
from synapse.flow import gate, simulate, store
from synapse.flow.store import FlowRegistryError


@pytest.fixture
def rp(tmp_path):
    root, prompts = roots(tmp_path)
    add(root, prompts)
    return root, prompts


def codes(result):
    return {i.code for i in result.issues}


def test_gate_ok_for_example(rp):
    root, prompts = rp
    result = gate.run("lost_card_line", "v001", root=root, prompts_root=prompts)
    assert result.ok and result.issues == []
    assert result.walk.edges == result.walk.edges_covered == 12


def test_gate_fails_on_validation_issue(rp, monkeypatch):
    from synapse import specialists
    root, prompts = rp
    monkeypatch.setattr(specialists, "READ_ONLY", specialists.READ_ONLY | {"request_freeze", "confirm_freeze", "freeze_card"})
    result = gate.run("lost_card_line", "v001", root=root, prompts_root=prompts)
    assert not result.ok and "confirm_target_wrong" in codes(result)
    assert gate.reasons_for(result.issues) == ("validation_failed",)


def test_gate_fails_when_agent_prompt_registry_broken(rp):
    root, prompts = rp
    (prompts / "front_door" / "v001.md").write_text("changed after the seed was recorded")
    result = gate.run("lost_card_line", "v001", root=root, prompts_root=prompts)
    assert not result.ok and "prompt_registry_broken" in codes(result)
    assert gate.reasons_for(result.issues) == ("prompt_not_active",)


def test_gate_returns_agent_prompt_versions(rp):
    root, prompts = rp
    result = gate.run("lost_card_line", "v001", root=root, prompts_root=prompts)
    assert [(a["agent"], a["prompt_version"]) for a in result.agents] == [("front_door", "v001"), ("lost_card", "v001")]
    assert all(len(a["system_sha256"]) == 64 for a in result.agents)


def test_gate_fails_when_edge_has_no_witness(rp, monkeypatch):
    root, prompts = rp
    real = simulate.walk
    monkeypatch.setattr(simulate, "walk", lambda d, c: simulate.WalkResult(real(d, c).edges, 10, []))
    result = gate.run("lost_card_line", "v001", root=root, prompts_root=prompts)
    assert not result.ok and "edge_not_covered" in codes(result)
    assert gate.reasons_for(result.issues) == ("walk_failed",)


def test_gate_fails_on_walk_issues(rp, monkeypatch):
    from synapse.flow.validate import Issue
    root, prompts = rp
    real = simulate.walk
    monkeypatch.setattr(simulate, "walk", lambda d, c: simulate.WalkResult(real(d, c).edges, real(d, c).edges,
                                                                          [Issue("edge_unreachable", "front", "x")]))
    assert not gate.run("lost_card_line", "v001", root=root, prompts_root=prompts).ok


def test_gate_recomputes_not_reads_stored_result(rp):
    root, prompts = rp
    store.publish("lost_card_line", "v001", actor="t", channel="shell", approval=None, reason="r", root=root,
                  prompts_root=prompts)
    assert gate.run("lost_card_line", "v001", root=root, prompts_root=prompts).ok
    (prompts / "lost_card" / "v001.md").unlink()  # the stored gate still says ok; the files no longer do
    assert store.read("lost_card_line", "v001", root).flow == "lost_card_line"
    assert not gate.run("lost_card_line", "v001", root=root, prompts_root=prompts).ok


def test_gate_refuses_a_file_that_changed(rp):
    root, prompts = rp
    path = root / "lost_card_line" / "v001.yaml"
    path.write_text(path.read_text() + "# edited\n")
    with pytest.raises(FlowRegistryError):
        gate.run("lost_card_line", "v001", root=root, prompts_root=prompts)


def test_gate_has_no_path_cap(tmp_path, monkeypatch):
    # 30 say steps, each going to the next step or the one after: the number of paths is exponential
    n = 30
    steps = "\n".join(f"  s{i}: {{type: say, line: GREETING, timeout_s: 5, on: {{ok: s{i + 1}, timeout: s{min(i + 2, n)}}}}}"
                      for i in range(n))
    text = f"schema: 1\nflow: lost_card_line\nstart: s0\nsteps:\n{steps}\n  s{n}: {{type: end}}\n"
    root, prompts = roots(tmp_path)
    add(root, prompts, text)
    monkeypatch.setattr(simulate, "all_paths", lambda *a, **k: pytest.fail("the gate must not enumerate paths"))
    result = gate.run("lost_card_line", "v001", root=root, prompts_root=prompts)
    assert result.ok and result.walk.edges == 2 * n
