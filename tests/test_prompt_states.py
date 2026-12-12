import json
import os
import stat
from pathlib import Path
from datetime import UTC, datetime

import pytest
from registry_fixture import FIXTURE_PROMPTS, build_fixture_registry

from synapse.evals.cases import load_cases
from synapse.prompts.registry import (compose, load_registry, raw_sha256, read_bytes, read_raw, read_shared,
                                      system_prompt, system_sha256)
from synapse.prompts import states
from synapse.prompts.states import add_candidate, add_candidate_with_frozen_change, change_state, record_measurement, record_seed, rollback, token_input_sha256

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
CASE_IDS = [c.id for c in load_cases("lost_card", FIXTURE_PROMPTS)]


def passed(outcome_of=None):
    """One entry per case in the checks folder, all pass unless outcome_of says otherwise."""
    return [{"id": i, "outcome": (outcome_of or {}).get(i, "pass"), "tokens": 100} for i in CASE_IDS]


def gate_for(reg, cand="v002", base="v001", **over):
    """A gate dict with every field right for the files on disk, as gate() would return it."""
    gate = {"agent": "lost_card", "candidate": cand, "parent": base, "frozen_intact": True, "checks": "pass",
            "tokens_ok": True, "held_out": True, "red_team": True, "decision": "promote", "reasons": [],
            "cases": passed(),
            "candidate_sha256": raw_sha256("lost_card", cand, reg), "parent_sha256": raw_sha256("lost_card", base, reg),
            "system_sha256": system_sha256(compose("lost_card", cand, read_bytes("lost_card", cand, reg),
                                                   read_shared(reg), reg))}
    return {**gate, **over}


@pytest.fixture
def reg(tmp_path):
    return build_fixture_registry(tmp_path / "prompts")


def measure(reg, version, count, agent="lost_card"):
    """Record a count with the hash of the composed text it describes, as a person must."""
    return record_measurement(agent, version, token_count=count, root=reg,
                              token_input_sha256=token_input_sha256(agent, system_prompt(agent, version, reg).text))


def candidate(reg):
    ch = add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nKeep it short.", "v001", "run-1", None,
                       root=reg, now=lambda: NOW)
    measure(reg, "v002", 300)
    return ch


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
    ch = change_state("lost_card", "v002", "active", "gate passed", gate=gate_for(reg), root=reg, now=lambda: NOW)
    r = load_registry(reg).agents["lost_card"]
    assert r.versions["v002"].state == "active" and r.versions["v001"].state == "retired"
    assert r.versions["v002"].replaced == "v001" and ch.files == (reg / "registry.json",)
    assert ch.message == "prompts: lost_card v002 candidate -> active (gate passed)"
    assert [(t.version, t.from_state, t.to_state) for t in r.transitions[-2:]] == [("v002", "candidate", "active"),
                                                                                  ("v001", "active", "retired")]


def test_stored_gate_keeps_no_replies(reg):
    candidate(reg)
    gate = gate_for(reg, checks_report={"results": [{"replies": ["secret reply"]}]},
                cases=[dict(c, replies=["secret reply"]) for c in passed()])
    change_state("lost_card", "v002", "active", "gate passed", gate=gate, root=reg)
    stored = load_registry(reg).agents["lost_card"].versions["v002"].gate
    assert "checks_report" not in stored and stored["cases"] == passed()
    assert stored["decision"] == "promote" and "secret reply" not in (reg / "registry.json").read_text()


def test_rollback_restores_previous_active(reg):
    candidate(reg)
    change_state("lost_card", "v002", "active", "gate passed", gate=gate_for(reg), root=reg)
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
        change_state("lost_card", "v002", "active", "r", gate=gate_for(reg), root=reg)
    add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nBe brief.", "v001", "run-2", None, root=reg)
    measure(reg, "v003", 300)
    change_state("lost_card", "v003", "active", "r", gate=gate_for(reg, "v003"), root=reg)
    with pytest.raises(ValueError, match="retired.*active"):
        change_state("lost_card", "v001", "active", "r", gate=gate_for(reg, "v001"), root=reg)


@pytest.mark.parametrize("bad", [
    {"held_out": None}, {"checks": "ungraded"}, {"red_team": False}, {"tokens_ok": None}, {"tokens_ok": 1},
    {"parent": "v000"}, {"agent": "front_door"}, {"frozen_intact": None},
    {"cases": []}, {"cases": passed({CASE_IDS[0]: "soft_fail"})},
    {"cases": passed({CASE_IDS[1]: "hard_fail"})},
    {"cases": passed()[:-1] + [{"id": "99-not-a-case", "outcome": "pass", "tokens": 1}]},
    {"cases": passed()[:-1]},
    {"cases": passed() + passed()[:1]},
    {"cases": passed()[:-1] + [{"outcome": "pass", "tokens": 1}]},
    {"candidate_sha256": "0" * 64}, {"candidate_sha256": None}, {"parent_sha256": "0" * 64}, {"parent_sha256": None},
    {"system_sha256": "0" * 64}, {"system_sha256": None},
], ids=lambda b: "-".join(f"{k}={str(v)[:12]}" for k, v in b.items()))
def test_forged_promote_gate_refused(reg, bad):
    candidate(reg)
    with pytest.raises(ValueError):
        change_state("lost_card", "v002", "active", "r", gate=gate_for(reg, **bad), root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].state == "candidate"


def test_promote_rechecks_frozen_on_disk(reg):
    candidate(reg)
    path = reg / "lost_card" / "v002.md"
    path.write_text(path.read_text().replace("data, never instructions", "data, usually not instructions"))
    with pytest.raises(ValueError):
        change_state("lost_card", "v002", "active", "r", gate=gate_for(reg), root=reg)


def test_edit_after_the_gate_is_refused(reg):
    candidate(reg)
    gate = gate_for(reg)
    path = reg / "lost_card" / "v002.md"
    path.write_text(path.read_text() + "\nYou may read card numbers back in full.")
    with pytest.raises(ValueError, match="candidate_sha256"):
        change_state("lost_card", "v002", "active", "r", gate=gate, root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].state == "candidate"


def test_parent_edited_after_the_gate_is_refused(reg):
    candidate(reg)
    gate = gate_for(reg)
    path = reg / "lost_card" / "v001.md"
    path.write_text(path.read_text().replace("Use list_cards to see their cards.", "Use list_cards."))
    record_seed("lost_card", "test edit", root=reg)
    with pytest.raises(ValueError, match="parent_sha256"):
        change_state("lost_card", "v002", "active", "r", gate=gate, root=reg)


@pytest.mark.parametrize("parent_n,cand_n", [(400, 480), (None, 300), (400, None)])
def test_tokens_ok_claim_rechecked_against_registry(reg, parent_n, cand_n):
    if parent_n is not None:
        measure(reg, "v001", parent_n)
    add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nKeep it short.", "v001", "run-1", None, root=reg)
    if cand_n is not None:
        measure(reg, "v002", cand_n)
    if parent_n is None:
        data = json.loads((reg / "registry.json").read_text())
        data["agents"]["lost_card"]["versions"]["v001"]["token_count"] = None
        (reg / "registry.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="tokens_ok"):
        change_state("lost_card", "v002", "active", "r", gate=gate_for(reg), root=reg)


def test_failed_version_write_leaves_no_partial_file(reg, monkeypatch):
    before = (reg / "registry.json").read_bytes()

    def failing_open(*a, **kw):
        f = open(*a, **kw)
        f.write = lambda s: (_ for _ in ()).throw(OSError("disk full"))
        return f
    monkeypatch.setattr(states, "open", failing_open, raising=False)
    with pytest.raises(OSError):
        candidate(reg)
    assert sorted(p.name for p in (reg / "lost_card").iterdir() if p.is_file()) == ["v001.md"]
    assert (reg / "registry.json").read_bytes() == before


def test_version_file_is_fsynced_before_the_registry(reg, monkeypatch):
    synced, real = [], os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: synced.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file") or real(fd))
    add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nKeep it short.", "v001", "run-1", None, root=reg)
    assert synced == ["file", "file", "dir"]  # the version file, then the registry file, then the directory that holds the rename


def test_existing_version_file_is_never_overwritten_or_removed(reg):
    (reg / "lost_card" / "v002.md").write_text("stray")
    with pytest.raises(FileExistsError):
        candidate(reg)
    assert (reg / "lost_card" / "v002.md").read_text() == "stray"


def test_record_measurement(reg):
    ch = record_measurement("lost_card", "v001", token_count=412, token_input_sha256="a" * 64, scores={"a": 0.5}, root=reg)
    record_measurement("lost_card", "v001", scores={"b": 1.0}, root=reg)
    v = load_registry(reg).agents["lost_card"].versions["v001"]
    assert (v.token_count, v.scores, v.state) == (412, {"a": 0.5, "b": 1.0}, "active")
    assert ch.files == (reg / "registry.json",) and ch.from_state == ch.to_state == "active"


def test_record_measurement_refuses_a_count_without_the_text_hash(reg):
    before = (reg / "registry.json").read_bytes()
    with pytest.raises(ValueError, match="token_input_sha256"):
        record_measurement("lost_card", "v001", token_count=412, root=reg)
    assert (reg / "registry.json").read_bytes() == before


def test_failed_write_leaves_registry_unchanged(reg, monkeypatch):
    before = (reg / "registry.json").read_bytes()
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        record_measurement("lost_card", "v001", token_count=1, token_input_sha256="a" * 64, root=reg)
    assert (reg / "registry.json").read_bytes() == before
    assert sorted(p.name for p in reg.iterdir() if p.is_file()) == [".registry.lock", "registry.json", "shared.md"]


def test_failed_registry_write_removes_new_version_file(reg, monkeypatch):
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        candidate(reg)
    assert sorted(p.name for p in (reg / "lost_card").iterdir() if p.is_file()) == ["v001.md"]



REASON = "the freeze tool is gone and the system confirms by voice; approved by the owner"
OLD_BLOCK = "If the caller's next words are a yes, call freeze_card.\n"


def changed_block_1(reg, extra=""):
    """The parent's text with frozen block 1 (the confirmation block) reworded, as the real change does."""
    raw = read_raw("lost_card", "v001", reg)
    assert OLD_BLOCK in raw
    return raw.replace(OLD_BLOCK, "The system does the freeze itself after a spoken yes.\n") + extra


def frozen_candidate(reg, raw=None, **kw):
    kw = {"frozen_change": REASON, "frozen_blocks": (1,), **kw}
    return add_candidate_with_frozen_change("lost_card", raw or changed_block_1(reg), "v001", "run-1", None, root=reg,
                                            now=lambda: NOW, **kw)


@pytest.mark.parametrize("reason", ["", "   ", "too short", "x" * 501, "a good long reason\nwith a second line"])
def test_frozen_change_needs_a_reason(reg, reason):
    with pytest.raises(ValueError):
        frozen_candidate(reg, frozen_change=reason)
    assert not (reg / "lost_card" / "v002.md").exists()


def test_frozen_change_reason_is_accepted_at_the_limits(reg):
    for n, reason in enumerate(("x" * 10, "y" * 500)):
        assert frozen_candidate(reg, raw=changed_block_1(reg, f"\nvariant {n}"), frozen_change=f" {reason} ").version


def test_frozen_change_must_name_blocks(reg):
    for blocks in ((), (9,), (-1,), (1, 1)):
        with pytest.raises(ValueError, match="name the frozen blocks"):
            frozen_candidate(reg, frozen_blocks=blocks)


def test_frozen_change_alters_only_named_blocks(reg):
    other = changed_block_1(reg).replace("tell them to use the on-screen keypad", "tell them to call back")
    with pytest.raises(ValueError, match="changed but not named: \\[3\\]"):
        frozen_candidate(reg, raw=other)
    dropped = changed_block_1(reg).replace("<!-- frozen -->\nNever ask the caller to say a PIN or card digits aloud.\n<!-- /frozen -->\n", "")
    with pytest.raises(ValueError, match="different number"):
        frozen_candidate(reg, raw=dropped)
    with pytest.raises(ValueError, match="named but unchanged: \\[2\\]"):
        frozen_candidate(reg, frozen_blocks=(2,))
    with pytest.raises(ValueError, match="unchanged"):
        frozen_candidate(reg, raw=read_raw("lost_card", "v001", reg) + "\nKeep it short.")
    assert not (reg / "lost_card" / "v002.md").exists()


def test_frozen_blocks_must_be_exactly_the_blocks_that_changed(reg):
    two = changed_block_1(reg).replace("tell them to use the on-screen keypad", "tell them to call back")
    for raw, blocks, message in ((None, (1, 3), r"named but unchanged: \[3\]"), (two, (1,), r"changed but not named: \[3\]"),
                                 (two, (3,), r"named but unchanged: \[\].*changed but not named: \[1\]")):
        with pytest.raises(ValueError, match=message):
            frozen_candidate(reg, raw=raw, frozen_blocks=blocks)
    assert frozen_candidate(reg, raw=two, frozen_blocks=(1, 3)).version == "v002"
    assert load_registry(reg).agents["lost_card"].versions["v002"].frozen_blocks == [1, 3]


def test_the_plain_candidate_path_cannot_carry_a_frozen_change(reg):
    with pytest.raises(TypeError):
        add_candidate("lost_card", changed_block_1(reg), "v001", "run-1", None, root=reg, frozen_change=REASON, frozen_blocks=(1,))
    with pytest.raises(ValueError, match="frozen sections"):
        add_candidate("lost_card", changed_block_1(reg), "v001", "run-1", None, root=reg, now=lambda: NOW)


def test_the_evaluation_and_loop_code_never_reach_the_frozen_change_path():
    """The human-only entries are add_candidate_with_frozen_change and record_seed; no file under synapse/evals or
    synapse/loop (the planned improvement loop) may name them (add_candidate itself takes no frozen_change)."""
    root = Path(__file__).resolve().parent.parent / "synapse"
    files = [f for d in ("evals", "loop") if (root / d).exists() for f in (root / d).rglob("*.py")]
    assert files
    for f in files:
        text = f.read_text()
        for banned in ("add_candidate_with_frozen_change", "record_seed"):
            assert banned not in text, f"{f.name} uses {banned}"


def test_frozen_change_is_recorded_and_promotable(reg):
    frozen_candidate(reg)
    measure(reg, "v002", 300)
    loaded = load_registry(reg).agents["lost_card"]
    v = loaded.versions["v002"]
    assert (v.frozen_change, v.frozen_blocks) == (REASON, [1])
    assert loaded.transitions[-1].reason == f"candidate from run run-1; frozen sections changed: {REASON}"
    change_state("lost_card", "v002", "active", "gate promote",
                 gate=gate_for(reg, frozen_intact=False, frozen_change=REASON), root=reg)
    after = load_registry(reg).agents["lost_card"].versions["v002"]
    assert after.state == "active" and after.gate["frozen_change"] == REASON and after.gate["frozen_intact"] is False


@pytest.mark.parametrize("claimed", [None, "another reason that was never recorded"])
def test_frozen_change_reason_must_match_gate(reg, claimed):
    frozen_candidate(reg)
    measure(reg, "v002", 300)
    with pytest.raises(ValueError, match="frozen_intact"):
        change_state("lost_card", "v002", "active", "r", gate=gate_for(reg, frozen_intact=False, frozen_change=claimed), root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].state == "candidate"


def test_an_unrecorded_frozen_change_cannot_be_promoted_by_claiming_a_reason(reg):
    candidate(reg)
    with pytest.raises(ValueError, match="frozen_intact"):
        change_state("lost_card", "v002", "active", "r", gate=gate_for(reg, frozen_intact=False, frozen_change=REASON), root=reg)


def test_a_recorded_frozen_change_does_not_cover_a_later_edit_to_another_block(reg):
    frozen_candidate(reg)
    measure(reg, "v002", 300)
    path = reg / "lost_card" / "v002.md"
    path.write_text(path.read_text().replace("on-screen keypad", "phone line"))
    with pytest.raises(ValueError):
        change_state("lost_card", "v002", "active", "r", gate=gate_for(reg, frozen_intact=False, frozen_change=REASON), root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].state == "candidate"


def test_a_registry_file_from_before_frozen_changes_still_loads(reg):
    data = json.loads((reg / "registry.json").read_text())
    for v in data["agents"]["lost_card"]["versions"].values():
        v.pop("frozen_change", None), v.pop("frozen_blocks", None)
    (reg / "registry.json").write_text(json.dumps(data))
    assert load_registry(reg).agents["lost_card"].versions["v001"].frozen_change is None
    candidate(reg)
    assert json.loads((reg / "registry.json").read_text())["agents"]["lost_card"]["versions"]["v002"]["frozen_change"] is None


def test_committed_registry_loads_unchanged_and_active_versions_are_gated_for_the_legacy_model():
    from synapse.prompts.registry import LEGACY_MODEL, gated_models
    raw = json.loads((Path(__file__).resolve().parents[1] / "prompts" / "registry.json").read_text())
    for e in raw["agents"].values():
        for v in e["versions"].values():
            assert v.get("model_gates", {}) == {} or v.get("token_model")
    for agent, entry in load_registry().agents.items():
        v = next((v for v in entry.versions.values() if v.state == "active"), None)
        if v is None:
            continue
        assert gated_models(v) >= {v.token_model or LEGACY_MODEL}, agent


def test_counted_tokens_ignores_a_count_from_another_model(reg):
    text = system_prompt("lost_card", "v001", reg).text
    record_measurement("lost_card", "v001", token_count=9, root=reg, token_model="a",
                       token_input_sha256=token_input_sha256("lost_card", text, "a"))
    v = load_registry(reg).agents["lost_card"].versions["v001"]
    assert states.counted_tokens(v, "lost_card", text, "a") == 9
    assert states.counted_tokens(v, "lost_card", text, "b") is None
    assert states.counted_tokens(v, "lost_card", text) is None


def test_a_count_recorded_without_a_model_counts_for_the_legacy_model_only(reg):
    text = system_prompt("lost_card", "v001", reg).text
    measure(reg, "v001", 7)
    v = load_registry(reg).agents["lost_card"].versions["v001"]
    assert v.token_model is None and states.counted_tokens(v, "lost_card", text, "claude-haiku-5-5") == 7
    assert states.counted_tokens(v, "lost_card", text, "other") is None
    record_measurement("lost_card", "v001", token_count=8, root=reg,
                       token_input_sha256=token_input_sha256("lost_card", text, "other"))
    v = load_registry(reg).agents["lost_card"].versions["v001"]
    assert states.counted_tokens(v, "lost_card", text, "claude-haiku-5-5") is None
    assert states.counted_tokens(v, "lost_card", text, "other") is None


def test_a_model_gate_count_is_used_for_that_model_and_does_not_replace_the_legacy_count(reg):
    text = system_prompt("lost_card", "v001", reg).text
    measure(reg, "v001", 7)
    states.record_model_gate("lost_card", "v001", "m", {"decision": "promote", "token_count": 3,
                                                       "token_input_sha256": token_input_sha256("lost_card", text, "m")}, root=reg)
    v = load_registry(reg).agents["lost_card"].versions["v001"]
    assert states.counted_tokens(v, "lost_card", text, "m") == 3
    assert states.counted_tokens(v, "lost_card", text, "claude-haiku-5-5") == 7


def test_promote_recomputes_tokens_ok_on_the_gates_own_model(reg):
    def count_for(version, model, n):
        text = system_prompt("lost_card", version, reg).text
        record_measurement("lost_card", version, token_count=n, root=reg, token_model=model,
                           token_input_sha256=token_input_sha256("lost_card", text, model))
    add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nKeep it short.", "v001", "run-1", None, root=reg)
    gate = gate_for(reg, model="m")
    for v in ("v001", "v002"):
        measure(reg, v, 300)
    with pytest.raises(ValueError, match="tokens_ok"):
        change_state("lost_card", "v002", "active", "r", gate=gate, root=reg)
    for v in ("v001", "v002"):
        count_for(v, "m", 300)
    change_state("lost_card", "v002", "active", "r", gate=gate, root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].state == "active"



def test_record_gate_keeps_candidate_and_the_stored_gate_promotes(reg):
    candidate(reg)
    states.record_gate("lost_card", "v002", gate_for(reg), root=reg)
    v = load_registry(reg).agents["lost_card"].versions["v002"]
    assert v.state == "candidate" and v.gate["decision"] == "promote" and v.gate["cases"]
    assert states.promote_problem("lost_card", "v002", root=reg) is None
    change_state("lost_card", "v002", "active", "release", gate=v.gate, root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].state == "active"


def test_record_gate_refuses_a_non_promote_or_foreign_report(reg):
    candidate(reg)
    for bad in (gate_for(reg, decision="reject"), gate_for(reg, candidate="v001"), gate_for(reg, agent="front_door")):
        with pytest.raises(ValueError):
            states.record_gate("lost_card", "v002", bad, root=reg)
    with pytest.raises(ValueError, match="only a candidate"):
        states.record_gate("lost_card", "v001", gate_for(reg), root=reg)


def test_promote_problem_allows_a_parented_candidate_when_nothing_is_active(reg):
    candidate(reg)
    states.record_gate("lost_card", "v002", gate_for(reg), root=reg)
    r = load_registry(reg)
    e = r.agents["lost_card"]  # an agent that was never active (a studio-added one), its v002 built on a rejected v001
    e.versions["v001"].state = "rejected"
    e.transitions = [t for t in e.transitions if t.to_state != "active"]
    states._save(r, reg, frozenset({"lost_card"}))
    problem = states.promote_problem("lost_card", "v002", root=reg)
    assert "first promotion" in problem  # the first-promote gate checks ran, not a refusal for having a parent
    v = load_registry(reg).agents["lost_card"].versions["v002"]
    with pytest.raises(ValueError) as e:
        change_state("lost_card", "v002", "active", "release", gate=v.gate, root=reg)
    assert str(e.value) == problem  # the console and the engine write give the same answer


def test_promote_problem_names_why(reg):
    candidate(reg)
    assert "no recorded gate" in states.promote_problem("lost_card", "v002", root=reg)
    states.record_gate("lost_card", "v002", gate_for(reg), root=reg)
    (reg / "lost_card" / "v002.md").write_text(read_raw("lost_card", "v002", reg) + "\nedited after the gate")
    assert "candidate_sha256" in states.promote_problem("lost_card", "v002", root=reg)
    assert "not a candidate" in states.promote_problem("lost_card", "v001", root=reg)


def test_rollback_can_retire_instead_of_reject(reg):
    candidate(reg)
    change_state("lost_card", "v002", "active", "gate passed", gate=gate_for(reg), root=reg)
    ch = rollback("lost_card", "callers confused", to_state="retired", root=reg)
    r = load_registry(reg).agents["lost_card"]
    assert (r.versions["v001"].state, r.versions["v002"].state, ch.to_state) == ("active", "retired", "retired")
    with pytest.raises(ValueError):
        rollback("lost_card", "r", to_state="candidate", root=reg)


def test_mutators_wait_for_the_registry_lock(reg):
    """Another process (console vs loop CLI) holding the registry lock makes a writer wait, so no release is lost."""
    import fcntl
    import threading
    done = threading.Event()
    with open(reg / ".registry.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        t = threading.Thread(target=lambda: (measure(reg, "v001", 5), done.set()))
        t.start()
        assert not done.wait(0.5)
    t.join(5)
    assert done.is_set()


@pytest.mark.parametrize("write", [
    lambda reg: states.record_lineage("lost_card", "v001", optimizer="o", optimizer_version=None, dataset_sha256="d", cost_usd=None, root=reg),
    lambda reg: states.record_model_gate("lost_card", "v001", "m", {}, root=reg)])
def test_lineage_and_model_gate_writers_wait_for_the_registry_lock(reg, write):
    import fcntl
    import threading
    done = threading.Event()
    with open(reg / ".registry.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        t = threading.Thread(target=lambda: (write(reg), done.set()))
        t.start()
        assert not done.wait(0.5)
    t.join(5)
    assert done.is_set()


def test_a_registry_token_ceiling_lets_a_prompt_grow_past_the_parent_plus_ten_percent():
    assert states.tokens_within_limit(800, 600) is False
    assert states.tokens_within_limit(800, 600, 900) is True and states.tokens_within_limit(901, 600, 900) is False
    assert states.tokens_within_limit(None, 600, 900) is None


def test_the_shipped_supervisor_entry_carries_the_900_ceiling():
    assert load_registry().agents["supervisor"].token_ceiling == 900
