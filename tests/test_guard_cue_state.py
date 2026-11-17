"""Per-call cue state in mask_display: a PIN, OTP or card number said in pieces is withheld; no cue, no change."""
import pytest

from synapse import guard
from synapse.callstate.transcript import add_line
from synapse.guard import cue_state, mask_display

W = "[number withheld]"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    cue_state.d.clear()
    t = [0.0]
    monkeypatch.setattr(cue_state, "clock", lambda: t[0])
    cue_state.t = t
    yield
    cue_state.d.clear()


def run(call, lines):
    return [mask_display(text, call) for _, text in lines]


# (who, text, withheld?) in order, one call
SCENARIOS = {
    "digits in pieces": [("agent", "What is your PIN?", 0), ("caller", "the first is 4 8", 1), ("caller", "2 1", 1)],
    "words in pieces": [("agent", "please say your pin", 0), ("caller", "four eight", 1), ("caller", "two one", 1)],
    "caller cue, caller pieces": [("caller", "my passcode is coming", 0), ("caller", "one two", 1), ("caller", "three four", 1)],
    "across two speakers": [("agent", "read me the one-time code", 0), ("caller", "six", 1), ("agent", "six, got it", 1), ("caller", "two nine", 1)],
    "card number": [("agent", "your card number please", 0), ("caller", "four one one one", 1), ("caller", "one one one one", 1)],
    "cvv three words": [("agent", "the security code on the back", 0), ("caller", "one two three", 1)],
    "no cue, bare words stay": [("caller", "four eight", 0), ("caller", "two one", 0)],
    "no cue, short digits stay": [("caller", "I need 2 tickets", 0), ("caller", "code 12", 0)],
}


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenarios(name):
    for who, text, withheld in SCENARIOS[name]:
        out = mask_display(text, "c1")
        assert (W in out) == bool(withheld) or not withheld and out == mask_display(text), (name, text, out)
        if withheld:
            assert not any(c.isdigit() for c in out) and "eight" not in out and "two" not in out, out


def test_no_call_id_is_the_old_behaviour():
    mask_display("what is your pin", None)
    assert mask_display("four eight") == "four eight" == mask_display("four eight", None)


def test_window_ends_after_n_lines():
    mask_display("your pin", "c")
    assert [mask_display("one", "c") for _ in range(12)] == [W] * 12  # digits-only lines draw on their own count
    assert mask_display("one", "c") == "one"  # never expires: mutant


def test_window_ends_after_ttl():
    mask_display("your pin", "c")
    cue_state.t[0] = 31
    assert mask_display("one", "c") == "one"


def test_cue_renews_window():
    mask_display("your pin", "c")
    for _ in range(3):
        mask_display("ok", "c")
    mask_display("pin again", "c")
    assert mask_display("one", "c") == W


def test_state_is_per_call():
    mask_display("your pin", "a")
    assert mask_display("four eight", "b") == "four eight"  # leak across calls: mutant
    assert mask_display("four eight", "a") == W


def test_end_clears():
    mask_display("your pin", "a")
    cue_state.end("a")
    assert mask_display("four eight", "a") == "four eight"


def test_transcript_line_path():
    lines = []
    add_line(lines, "agent", "say your pin", 0, "t", call_id="c")
    add_line(lines, "caller", "four eight", 1, "t", call_id="c")
    add_line(lines, "caller", "four eight", 2, "t", call_id="other")
    assert [l["text"] for l in lines] == ["say your pin", W, "four eight"]
    add_line(lines, "caller", "four eight", 2, "t", call_id="c")  # a repeated seq consumes nothing
    assert cue_state.d["c"][1] == 11


def test_bounded_under_hostile_calls(monkeypatch):
    monkeypatch.setattr(cue_state, "max_calls", 1000)
    for i in range(50_000):
        mask_display("pin", f"call-{i}")
    assert len(cue_state.d) <= 1000


def test_expired_entries_are_dropped():
    for i in range(100):
        mask_display("pin", f"c{i}")
    cue_state.t[0] = 100
    mask_display("hello", "x")
    assert not cue_state.d


def test_state_holds_no_text():
    mask_display("my pin is 4821", "c")
    assert "4821" not in repr(cue_state.d)


def test_call_end_clears_in_call_state():
    from synapse.callstate.app import new_events
    mask_display("your pin", "c9")
    new_events({"state": "verified", "id": "c9", "transcript": []}, {"state": "ended", "id": "c9", "transcript": [], "ended_reason": "x"})
    assert "c9" not in cue_state.d


def test_cue_from_other_speaker_turn_counts():
    lines = []
    add_line(lines, "agent", "say your pin", 0, "t", call_id="c")
    add_line(lines, "person", "four eight", 1, "t", call_id="c")
    assert lines[1]["text"] == W


# --- cross-turn: year-less dates and bare "code 12" in a cue context
@pytest.mark.parametrize("cue", ["what is your date of birth", "say your pin", "your one-time code please"])
@pytest.mark.parametrize("said", ["14 March", "the fourteenth of March", "March 14th", "code 12", "the first is 4 8"])
def test_cue_context_withholds_yearless_date_and_short_code(cue, said):
    mask_display(cue, "c")
    out = mask_display(said, "c")
    assert W in out and not any(c.isdigit() for c in out) and not any(w in out.lower() for w in ("march", "fourteenth", "14", "12")), out


@pytest.mark.parametrize("said", ["my date of birth is 14 March", "I was born on the fourteenth of March", "birthday is March 14th"])
def test_birth_line_withholds_yearless_date_alone(said):
    assert W in mask_display(said) and "March" not in mask_display(said)


@pytest.mark.parametrize("said", ["on 14 March I called", "the 14th of March", "code 12", "I will march on Monday", "may I ask", "see you 5 May at 10"])
def test_no_cue_dates_and_short_codes_stay_readable(said):
    assert mask_display(said, "c") == said == mask_display(said)


def test_window_ends_for_dates():
    mask_display("your date of birth", "c")
    cue_state.t[0] = 31
    assert mask_display("14 March", "c") == "14 March"


def test_unknown_state_fails_closed(monkeypatch):
    def boom(*a):
        raise RuntimeError
    monkeypatch.setattr(cue_state, "step", boom)
    assert W in mask_display("code 12", "c") and "March" not in mask_display("14 March", "c")
    assert mask_display("hello", None) == "hello"


def test_otp_one_digit_per_line_is_withheld_to_the_end():
    mask_display("read me the one-time code", "c")
    assert [mask_display(d, "c") for d in ("four", "8", "two", "one", "nine", "five")] == [W] * 6


def test_digit_lines_still_bounded():
    mask_display("your pin", "c")
    assert [mask_display("four", "c") for _ in range(12)] == [W] * 12
    assert mask_display("four", "c") == "four"


def test_number_lines_with_words_still_drain_the_window():
    mask_display("your pin", "c")
    for _ in range(4):
        mask_display("I have 2 cards", "c")
    assert mask_display("four", "c") == "four"
