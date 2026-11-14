"""Deterministic naturalness checks: synthetic fixtures only; the real owner call is local and never printed."""
import json
from pathlib import Path

import pytest

from synapse.evals import naturalness as n
from synapse.workers import lines

FIX = Path(__file__).parent / "fixtures" / "naturalness"
REAL = "results/qa/owner-call-8129196c.json"
BAD = {"bad_stacked_fixed": 4, "bad_repeated_ask": 1, "bad_transfer_loop": {5, 7}, "bad_duplicate_2s": 2,
       "bad_long": 3, "bad_banned": 5, "bad_digits": 6}


def run(name):
    tr, ended = n.load_call(FIX / f"{name}.json")
    return n.run_checks(tr, ended_reason=ended)


def failed(results):
    return {r.id for r in results if not r.passed}


def A(at, text, **k):
    return {"at": at, "who": "agent", "text": text, **k}


def C(at, text="ok"):
    return {"at": at, "who": "caller", "text": text}


def test_good_passes_all():
    res = run("good")
    assert [r.id for r in res] == [1, 2, 3, 4, 5, 6, 7] and n.passed_all(res)


@pytest.mark.parametrize("name,cid", BAD.items())
def test_bad_fails_exactly_its_check(name, cid):
    # the shipped transfer-back line itself says "main menu", a banned phrase: check 5 fires with 7 on the loop fixture
    assert failed(run(name)) == (cid if isinstance(cid, set) else {cid})


def test_code_line_then_model_repeat_fails_checks_1_and_2():
    tr = [C(0.0), A(1.0, lines.TRANSFER_NOT_POSSIBLE, fixed=True), A(1.5, lines.TRANSFER_NOT_POSSIBLE + " What else?")]
    assert failed(n.run_checks(tr)) == {1, 2}


def test_code_line_then_model_repeat_with_gap_fails_check_1_only():
    tr = [C(0.0), A(1.0, lines.TRANSFER_NOT_POSSIBLE, fixed=True), A(30.0, lines.TRANSFER_NOT_POSSIBLE + " What else?")]
    assert failed(n.run_checks(tr)) == {1}


def test_timestamps_as_floats_and_strings_agree():
    tr, ended = n.load_call(FIX / "bad_duplicate_2s.json")
    fl = [dict(t, at=1000.0 + i * 5 if i != 2 else 1050.0) for i, t in enumerate(tr)]
    fl[3]["at"] = 1050.8
    assert failed(n.run_checks(fl)) == {2}
    assert failed(n.run_checks(tr, ended_reason=ended)) == {2}


def test_fixed_marker_wins_over_text():
    # stacked by marker although neither text is in fixed_lines
    tr = [C(0), A(1, "Alpha one.", fixed=True), A(9, "Beta two.", fixed=True)]
    assert failed(n.run_checks(tr, fixed_lines=())) == {4}
    # fixed: false wins over a text that is a known fixed line
    tr = [C(0), A(1, lines.GREETING, fixed=False), A(9, lines.HOP_LIMIT, fixed=False)]
    assert 4 not in failed(n.run_checks(tr))


def test_stacked_fixed_by_text_and_caller_turn_between_is_fine():
    tr = [C(0), A(1, lines.HOP_LIMIT), A(9, lines.KEYPAD_ENTRY)]
    assert failed(n.run_checks(tr)) == {4}
    tr = [C(0), A(1, lines.HOP_LIMIT), C(5), A(9, lines.KEYPAD_ENTRY)]
    assert n.passed_all(n.run_checks(tr))


def test_transfer_marker_wins_over_text():
    t = lines.transfer_line("lost_card")
    tr = [C(0), A(1, "One."), A(2, t, transfer=False), A(3, "Two."), A(4, "Three."), A(5, "Four. Five. Six.", transfer=True)]
    assert 7 not in failed(n.run_checks(tr, ended_reason="hangup"))
    tr = [C(0), A(1, "Back.", transfer=True), A(2, "Go.", transfer=True)]
    assert failed(n.run_checks(tr, ended_reason="hangup")) == {7}


def test_transfer_by_text_and_one_per_three_turns():
    t = lines.transfer_line("lost_card")
    tr = [A(0, "One."), A(1, t), A(2, "Two."), A(3, "Three."), A(4, "Over to you.", transfer=True), A(5, "Four.")]
    assert n.passed_all(n.run_checks(tr))
    tr = [A(0, "One."), A(1, t), A(2, "Two."), A(3, "Over to you.", transfer=True), A(4, "Three."), A(5, "Four.")]
    assert failed(n.run_checks(tr)) == {7}


def test_transfer_back_then_end():
    back = [C(0), A(1, "One."), A(2, lines.BACK_AT_MENU), A(3, "Two.")]
    assert failed(n.run_checks(back, ended_reason="closed")) == {5, 7}
    assert failed(n.run_checks(back, ended_reason="expired")) == {5, 7}
    assert failed(n.run_checks(back, ended_reason="hangup")) == {5}
    assert failed(n.run_checks(back + [A(4, "Three."), A(5, "Four.")], ended_reason="closed")) == {5}


def test_read_back_exempt_from_length():
    tr = [A(0, "I'll freeze your debit card ending one two three four. Shall I go ahead? " + "More words here. " * 20)]
    assert n.passed_all(n.run_checks(tr))
    tr = [A(0, "Right then. " + "More words here. " * 20)]
    assert failed(n.run_checks(tr)) == {3}


@pytest.mark.parametrize("text", ["Please tell me your PIN.", "Can you say your card number out loud?",
                                  "Read out the digits to me.", "Tell me your number now."])
def test_digit_asks(text):
    assert failed(n.run_checks([A(0, text)])) == {6}


def test_keypad_ask_is_not_a_digit_ask():
    assert n.run_checks([A(0, lines.KEYPAD_ENTRY)])[5].passed


def test_evidence_is_agent_only_and_short():
    for name in BAD:
        tr, ended = n.load_call(FIX / f"{name}.json")
        for r in n.run_checks(tr, ended_reason=ended):
            assert (not r.passed) == bool(r.evidence)
            for e in r.evidence:
                assert tr[e["turn_index"]]["who"] == "agent" and len(e["quote"]) <= 80
                assert tr[e["turn_index"]]["text"].startswith(e["quote"])


def test_load_call_object_and_bare_list(tmp_path):
    tr, _ = n.load_call(FIX / "good.json")
    p = tmp_path / "l.json"
    p.write_text(json.dumps(tr))
    assert n.load_call(p) == (tr, None)
    assert n.load_call(FIX / "good.json")[1] == "closed"


def test_cli_exit_codes(tmp_path, capsys):
    assert n.main([str(FIX / "good.json")]) == 0
    out = capsys.readouterr().out
    assert out.count("PASS") == 7
    assert n.main([str(FIX / "bad_banned.json")]) == 1
    assert "FAIL" in capsys.readouterr().out
    assert n.main([str(FIX / "bad_banned.json"), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)[4]["passed"] is False


def test_pure_no_network_or_model_imports():
    src = Path(n.__file__).read_text()
    assert not any(w in src for w in ("import httpx", "import anthropic", "import livekit", "import requests", "socket"))


def test_owner_call_fails_when_present():
    here = Path(__file__).resolve()
    for root in (here.parents[1], *here.parents):
        if (root / REAL).exists():
            tr, ended = n.load_call(root / REAL)
            break
    else:
        pytest.skip("owner call file not present (local only)")
    res = n.run_checks(tr, ended_reason=ended)
    assert not n.passed_all(res)
    assert failed(res) & {1, 4, 7}
