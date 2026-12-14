"""mask_display(durations=True): a timeout in seconds ("1800 seconds") stays readable on the console's studio routes;
every secret, amount and id around it is still withheld. The default masker is unchanged."""
import pytest

from synapse.guard import mask_display

W = "[number withheld]"


@pytest.mark.parametrize("text", [
    "The flow times out after 1800 seconds.",
    "1800 seconds",
    "a timeout of 3600 secs and a hold of 1200 sec",
    "Hang up after 86400 seconds (one day).",
    "timeouts: 1800 seconds, 3600 seconds, 7200 seconds, 1200 seconds",
    "an 1800-second timeout", "an 1800 second timeout", "a 3600-sec hold",
])
def test_a_timeout_in_seconds_stays_readable(text):
    assert mask_display(text, durations=True) == text


@pytest.mark.parametrize("text", [
    "4111 seconds 1111 seconds 1111 seconds 1111 seconds", "4821 seconds", "1801 seconds", "4821-second",
    "4111 1111 1111 1800 seconds", "4111-1111-1111-1800 seconds", "4111111111111800 seconds", "123480 seconds",
    "12345678 seconds", "1.1800 seconds", "1,800 seconds",
    "my PIN is 1800 seconds", "pin 1800 seconds", "cvv 1800 seconds", "the code is 1800 seconds", "code 1800 seconds",
    "card ending 1800 seconds", "card 1800 seconds", "account 1800 seconds", "ending 1800 seconds", "last four 1800 seconds",
    "ref 1800 seconds", "born 1800 seconds", "customer 1800 seconds",
    "2500 pounds", "£1800 seconds", "$1800 seconds", "#1800 seconds", "1800 pounds", "1800 minutes", "1800 min",
    "1800 minimum", "1800 secondary", "1800--second", "1800s", "1800 s", "1800 secondsx", "1800 seconds_",
    "x1800 seconds", "1800\nseconds", "1800  seconds", "C1800 seconds",
    "one eight zero zero seconds",
])
def test_secrets_amounts_and_other_numbers_stay_withheld(text):
    out = mask_display(text, durations=True)
    assert W in out or "[customer]" in out, out
    assert not any(d in out for d in ("1800", "4111", "4821", "1801", "2500", "5678", "3480")), out


@pytest.mark.parametrize("text", ["１８００ seconds", "18​00 seconds"])
def test_other_encodings_of_the_same_timeout_read_as_ascii(text):
    assert mask_display(text, durations=True) == "1800 seconds"


def test_the_default_masker_still_withholds_it():
    assert mask_display("after 1800 seconds") == f"after {W} seconds"


def test_a_live_cue_on_a_call_still_withholds_it(monkeypatch):
    from synapse.guard import cue_state
    monkeypatch.setattr(cue_state, "step", lambda call_id, text: True)
    assert "1800" not in mask_display("after 1800 seconds", "c1", durations=True)


def test_a_pin_cue_line_withholds_the_timeout_beside_it():
    out = mask_display("PIN 4821, timeout 1800 seconds", durations=True)
    assert "4821" not in out and "1800" not in out


def test_many_timeouts_on_one_line_are_kept():
    line = "after 1800 seconds, " * 5
    assert mask_display(line, durations=True) == line


@pytest.mark.load_sensitive  # asserts a wall-clock bound
def test_many_timeouts_on_one_long_line_stay_linear():
    import time
    line = "after 1800 seconds, " * 5000
    t = time.perf_counter()
    assert mask_display(line, durations=True) == line
    assert time.perf_counter() - t < 2


def test_durations_true_is_passed_only_by_the_console_studio_routes():
    """The 1-in-60 window for a 4-digit factor written before "seconds" is acceptable only where no caller data arrives."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "synapse"
    found = sorted(str(p.relative_to(root)) for p in root.rglob("*.py")
                   if p.relative_to(root) != Path("guard/__init__.py") and re.search(r"durations\s*=\s*True", p.read_text(encoding="utf-8")))
    assert found == ["console/studio_api.py"]


def test_the_studio_routes_show_a_timeout_and_withhold_a_pin():
    from synapse.console.studio_api import lc_mask, mask
    msg = {"items": [{"role": "assistant", "payload": {"say": "The flow times out after 1800 seconds."}},
                     {"role": "admin", "payload": {"text": "my pin is 4821 seconds"}}]}
    out = mask(msg)
    assert out["items"][0]["payload"]["say"] == "The flow times out after 1800 seconds."
    assert "4821" not in out["items"][1]["payload"]["text"]
    assert lc_mask({"body": {"description": "timeout 3600 seconds"}})["body"]["description"] == "timeout 3600 seconds"


@pytest.mark.parametrize("text", [
    "Daily 06:00-22:00", "Gives the airport branch hours: daily 06:00-22:00.", "Open 9:00-17:30", "09:00 - 17:30",
    '{"hours": "Daily 06:00-22:00"}', "Mon-Fri 08:30-18:00, Sat 10:00-14:00", "00:00-23:59",
])
def test_a_range_of_clock_times_stays_readable(text):
    assert mask_display(text, durations=True) == text


@pytest.mark.parametrize("text", [
    "48:21-99:99", "12:34-56:78", "24:00-25:00", "06:60-22:00", "0600-2200", "06:00-22:00-11:00", "06:00-22:0011",
    "PIN 06:00-22:00", "my pin is 12:34-12:34", "card ending 06:00-22:00", "account 06:00-22:00", "born 06:00-22:00",
    "code 06:00-22:00",
])
def test_anything_but_a_clean_clock_range_stays_withheld(text):
    out = mask_display(text, durations=True)
    assert W in out, out
    assert not any(d in out for d in ("00-22", "34-56", "21-99", "00-25", "60-22", "0600", "4821", "34-12", "0011", "22:00-11")), out


def test_a_number_beside_a_clock_range_is_still_withheld():
    assert "4821" not in mask_display("Daily 06:00-22:00 4821", durations=True)
    assert mask_display("4821, open 06:00-22:00", durations=True) == f"{W}, open 06:00-22:00"


def test_the_default_masker_still_withholds_a_clock_range():
    assert "00-22" not in mask_display("Daily 06:00-22:00")
