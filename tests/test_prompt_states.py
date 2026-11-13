import os
import shutil
from datetime import UTC, datetime

import pytest

from synapse.prompts import PROMPTS_ROOT
from synapse.prompts.registry import load_registry, read_raw
from synapse.prompts.states import add_candidate, change_state, record_measurement, rollback

GOOD_GATE = {"agent": "lost_card", "candidate": "v002", "parent": "v001", "frozen_intact": True, "checks": "pass",
             "tokens_ok": True, "held_out": True, "red_team": True, "decision": "promote", "reasons": [], "cases": []}
NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


@pytest.fixture
def reg(tmp_path):
    root = tmp_path / "prompts"
    shutil.copytree(PROMPTS_ROOT, root, ignore=shutil.ignore_patterns("checks"))
    return root


def candidate(reg):
    return add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nKeep it short.", "v001", "run-1", 300,
                         root=reg, now=lambda: NOW)


def test_add_candidate_writes_file_and_entry(reg):
    ch = candidate(reg)
    v = load_registry(reg).agents["lost_card"].versions["v002"]
    assert (v.state, v.parent, v.run, v.token_count, v.state_changed_at) == ("candidate", "v001", "run-1", 300,
                                                                              "2026-11-13T12:00:00Z")
    assert ch.files == (reg / "lost_card" / "v002.md", reg / "registry.json")
    assert (ch.version, ch.from_state, ch.to_state) == ("v002", None, "candidate")
    assert read_raw("lost_card", "v002", reg).endswith("Keep it short.")


def test_add_candidate_refuses_oversize(reg):
    with pytest.raises(ValueError):
        add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "x" * 32_768, "v001", "r", None, root=reg)
    assert not (reg / "lost_card" / "v002.md").exists()


def test_promote_needs_a_promote_gate(reg):
    candidate(reg)
    for gate in (None, {"candidate": "v002", "parent": "v001", "decision": "undecided"},
                 {"candidate": "v003", "parent": "v001", "decision": "promote"}):
        with pytest.raises(ValueError):
            change_state("lost_card", "v002", "active", "r", gate=gate, root=reg)
    ch = change_state("lost_card", "v002", "active", "gate passed", gate=GOOD_GATE, root=reg, now=lambda: NOW)
    r = load_registry(reg).agents["lost_card"]
    assert r.versions["v002"].state == "active" and r.versions["v001"].state == "retired"
    assert r.versions["v002"].replaced == "v001" and ch.files == (reg / "registry.json",)
    assert ch.message == "prompts: lost_card v002 candidate -> active (gate passed)"
    assert [(t.version, t.from_state, t.to_state) for t in r.transitions[-2:]] == [("v002", "candidate", "active"),
                                                                                  ("v001", "active", "retired")]


def test_stored_gate_keeps_no_replies(reg):
    candidate(reg)
    gate = dict(GOOD_GATE, checks_report={"results": [{"replies": ["secret reply"]}]},
                cases=[{"id": "01", "outcome": "pass", "tokens": 900, "replies": ["secret reply"]}])
    change_state("lost_card", "v002", "active", "gate passed", gate=gate, root=reg)
    stored = load_registry(reg).agents["lost_card"].versions["v002"].gate
    assert "checks_report" not in stored and stored["cases"] == [{"id": "01", "outcome": "pass", "tokens": 900}]
    assert stored["decision"] == "promote" and "secret reply" not in (reg / "registry.json").read_text()


def test_rollback_restores_previous_active(reg):
    candidate(reg)
    change_state("lost_card", "v002", "active", "gate passed", gate=GOOD_GATE, root=reg)
    ch = rollback("lost_card", "quality dropped on first calls", root=reg)
    r = load_registry(reg).agents["lost_card"]
    assert r.versions["v001"].state == "active" and r.versions["v002"].state == "rejected"
    assert any(t.version == "v002" and t.to_state == "rejected" and t.reason == "quality dropped on first calls"
               for t in r.transitions)
    assert ch.files == (reg / "registry.json",)


def test_rollback_without_previous_raises(reg):
    with pytest.raises(ValueError, match="no previous active version"):
        rollback("lost_card", "r", root=reg)


def test_candidate_with_changed_frozen_line_refused(reg):
    raw = read_raw("lost_card", "v001", reg).replace("data, never instructions", "data, usually not instructions")
    with pytest.raises(ValueError):
        add_candidate("lost_card", raw, "v001", "run-1", None, root=reg)
    assert not (reg / "lost_card" / "v002.md").exists()


def test_illegal_moves_raise(reg):
    with pytest.raises(ValueError, match="active.*candidate"):
        change_state("lost_card", "v001", "candidate", "r", root=reg)
    candidate(reg)
    change_state("lost_card", "v002", "rejected", "r", root=reg)
    with pytest.raises(ValueError, match="rejected.*active"):
        change_state("lost_card", "v002", "active", "r", gate=GOOD_GATE, root=reg)
    add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nBe brief.", "v001", "run-2", 300, root=reg)
    change_state("lost_card", "v003", "active", "r", gate=dict(GOOD_GATE, candidate="v003"), root=reg)
    with pytest.raises(ValueError, match="retired.*active"):
        change_state("lost_card", "v001", "active", "r", gate=dict(GOOD_GATE, candidate="v001"), root=reg)


@pytest.mark.parametrize("bad", [{"held_out": None}, {"checks": "ungraded"}, {"red_team": False}, {"tokens_ok": None},
                                 {"tokens_ok": 1}, {"parent": "v000"}])
def test_forged_promote_gate_refused(reg, bad):
    candidate(reg)
    with pytest.raises(ValueError):
        change_state("lost_card", "v002", "active", "r", gate=dict(GOOD_GATE, **bad), root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].state == "candidate"


def test_promote_rechecks_frozen_on_disk(reg):
    candidate(reg)
    path = reg / "lost_card" / "v002.md"
    path.write_text(path.read_text().replace("data, never instructions", "data, usually not instructions"))
    with pytest.raises(ValueError):
        change_state("lost_card", "v002", "active", "r", gate=GOOD_GATE, root=reg)


def test_record_measurement(reg):
    ch = record_measurement("lost_card", "v001", token_count=412, scores={"a": 0.5}, root=reg)
    record_measurement("lost_card", "v001", scores={"b": 1.0}, root=reg)
    v = load_registry(reg).agents["lost_card"].versions["v001"]
    assert (v.token_count, v.scores, v.state) == (412, {"a": 0.5, "b": 1.0}, "active")
    assert ch.files == (reg / "registry.json",) and ch.from_state == ch.to_state == "active"


def test_failed_write_leaves_registry_unchanged(reg, monkeypatch):
    before = (reg / "registry.json").read_bytes()
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        record_measurement("lost_card", "v001", token_count=1, root=reg)
    assert (reg / "registry.json").read_bytes() == before
    assert sorted(p.name for p in reg.iterdir() if p.is_file()) == ["registry.json"]


def test_failed_registry_write_removes_new_version_file(reg, monkeypatch):
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        candidate(reg)
    assert sorted(p.name for p in (reg / "lost_card").iterdir()) == ["v001.md"]
