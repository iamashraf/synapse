"""SYNAPSE_CUE_* tune a deployment but never loosen it: below the default it is clamped, and the change is logged."""
import logging

import pytest

from synapse.guard import _CueState

NAMES = {"LINES": ("lines", 4), "DIGIT_LINES": ("digit_lines", 12), "SECONDS": ("seconds", 30), "CALLS": ("max_calls", 10000)}


@pytest.mark.parametrize("name", NAMES)
def test_a_value_below_the_default_is_clamped_and_warned(monkeypatch, caplog, name):
    attr, floor = NAMES[name]
    monkeypatch.setenv(f"SYNAPSE_CUE_{name}", "1")
    with caplog.at_level(logging.WARNING, logger="synapse.guard"):
        s = _CueState()
    assert getattr(s, attr) == floor
    msg = " ".join(r.getMessage() for r in caplog.records)
    assert f"SYNAPSE_CUE_{name}" in msg and "1" in msg and str(floor) in msg


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("value", ["0", "-5"])
def test_zero_and_negative_are_clamped_too(monkeypatch, caplog, name, value):
    attr, floor = NAMES[name]
    monkeypatch.setenv(f"SYNAPSE_CUE_{name}", value)
    with caplog.at_level(logging.WARNING, logger="synapse.guard"):
        s = _CueState()
    assert getattr(s, attr) == floor and caplog.records


@pytest.mark.parametrize("name", NAMES)
def test_the_default_and_a_higher_value_are_unchanged_and_silent(monkeypatch, caplog, name):
    attr, floor = NAMES[name]
    with caplog.at_level(logging.WARNING, logger="synapse.guard"):
        assert getattr(_CueState(), attr) == floor
        monkeypatch.setenv(f"SYNAPSE_CUE_{name}", str(floor + 5))
        assert getattr(_CueState(), attr) == floor + 5
    assert not caplog.records


@pytest.mark.parametrize("name", NAMES)
def test_a_garbage_value_gives_the_default_and_a_warning(monkeypatch, caplog, name):
    attr, floor = NAMES[name]
    monkeypatch.setenv(f"SYNAPSE_CUE_{name}", "garbage")
    with caplog.at_level(logging.WARNING, logger="synapse.guard"):
        assert getattr(_CueState(), attr) == floor
    msg = " ".join(r.getMessage() for r in caplog.records)
    assert f"SYNAPSE_CUE_{name}" in msg and "garbage" not in msg  # a value that is not a number may be a secret


def test_a_clamped_window_still_holds_the_cue_for_the_default_lines(monkeypatch):
    monkeypatch.setenv("SYNAPSE_CUE_LINES", "1")
    s = _CueState()
    s.step("c", "say your pin")
    assert s.d["c"][0] == 4
