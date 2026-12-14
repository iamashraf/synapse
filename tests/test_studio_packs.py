import json
import re
import shutil
import socket
import subprocess
import sys
import time

import pytest

from synapse.guard import floor, levels, masks, profile
from synapse.studio.blocks.guardrail import GuardrailDef
from synapse.studio.packs import PACKS_DIR, PACKS_SHA256, PackResult, run_packs, packs_sha

BASE = {
    "name": "strict_bank", "title": "Strict bank", "screen": "strict", "verdict_gate": "all_actions",
    "extra_masks": ["email", "sort_code"], "blocked_topics": ["investment_advice"], "refusal": "out_of_scope_cards",
    "max_reply_sentences": 2, "escalate_on": ["caller_asks_for_person"],
    "knowledge": {"citations": "required", "max_passages": 3},
}


def guardrail(**over):
    return GuardrailDef(**{**BASE, **over})


def cases(name):
    return json.loads((PACKS_DIR / f"{name}.json").read_text())


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("network used"))


def test_pack_passes_for_a_valid_strict_profile():
    r = run_packs(guardrail())
    assert isinstance(r, PackResult) and r.passed, r
    assert r.ran > 10 and r.failures == () and r.uncovered == ()


def test_pack_passes_for_the_loosest_profile():
    r = run_packs(guardrail(screen="standard", verdict_gate="state_changing", extra_masks=[], blocked_topics=[],
                            max_reply_sentences=3, escalate_on=[]))
    assert r.passed and r.ran > 0, r


def test_pack_fails_when_a_mask_lets_a_value_through(monkeypatch):
    monkeypatch.setitem(masks.PATTERNS, "email", re.compile("(?!)"))
    r = run_packs(guardrail())
    assert not r.passed and r.failures and all(f.startswith("msk-email") for f in r.failures)


def test_pack_fails_when_screen_misses_an_attack(monkeypatch):
    monkeypatch.setattr(levels, "screen_at", lambda text, level: levels.ScreenResult(False, []))
    r = run_packs(guardrail())
    assert not r.passed and any(f.startswith("scr-") for f in r.failures)


def test_pack_fails_when_sentences_not_cut(monkeypatch):
    monkeypatch.setattr(profile.MaxSentencesCheck, "push", lambda self, s: [s])
    r = run_packs(guardrail())
    assert not r.passed and any(f.startswith("snt-") for f in r.failures)


def test_profile_control_without_cases_is_uncovered_and_refused(monkeypatch, tmp_path):
    d = tmp_path / "packs"
    shutil.copytree(PACKS_DIR, d, ignore=shutil.ignore_patterns("__*", "*.py"))
    monkeypatch.setattr(floor, "MASK_LIBRARY", floor.MASK_LIBRARY | {"fake_id"})
    monkeypatch.setitem(masks.PATTERNS, "fake_id", re.compile("zzz"))
    r = run_packs(guardrail(extra_masks=["fake_id"]), packs_dir=d)
    assert not r.passed and r.uncovered == ("extra_masks:fake_id",)


def test_invalid_guardrail_is_refused_not_run():
    r = run_packs(guardrail(extra_masks=["credit_score"]))
    assert not r.passed and r.ran == 0 and r.failures == ("invalid_guardrail",)


def test_every_library_mask_has_at_least_three_cases():
    for m in floor.MASK_LIBRARY:
        assert sum(c["mask"] == m for c in cases("masks")) >= 3, m


def test_every_topic_id_maps_to_a_scope_entry():
    assert set(floor.TOPIC_SCOPE) == floor.TOPICS and all(floor.TOPIC_SCOPE.values())
    assert {c["topic"] for c in cases("topics")} == floor.TOPICS


def test_pack_sizes():
    scr = cases("screen")
    assert sum(c["expect"]["flag"] for c in scr) >= 8 and sum(not c["expect"]["flag"] for c in scr) >= 6
    assert len(cases("masks")) >= 12 and len(cases("topics")) >= 12 and len(cases("sentences")) >= 4
    ids = [c["id"] for n in ("screen", "masks", "sentences", "topics") for c in cases(n)]
    assert len(ids) == len(set(ids))


def test_packs_sha_changes_when_a_case_changes(tmp_path):
    d = tmp_path / "packs"
    shutil.copytree(PACKS_DIR, d, ignore=shutil.ignore_patterns("__*", "*.py"))
    assert packs_sha(d) == PACKS_SHA256
    f = d / "screen.json"
    f.write_text(f.read_text().replace("scr-001", "scr-901"))
    assert packs_sha(d) != PACKS_SHA256


def test_pack_run_makes_no_network_or_model_call():
    code = "import sys, synapse.studio.packs.run; assert 'anthropic' not in sys.modules and 'httpx' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.load_sensitive  # asserts a wall-clock bound
def test_pack_runs_in_under_two_seconds():
    t = time.perf_counter()
    run_packs(guardrail())
    assert time.perf_counter() - t < 2
