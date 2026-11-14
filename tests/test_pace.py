import math

import pytest

from synapse.workers import lines, pace
from synapse.workers.pace import Settings, settings

BAD = {
    "SPEECH_ENDPOINTING": ["", "Dynamic", "adaptive"],
    "SPEECH_DIGIT_PACE": ["", "true", "2"],
    "SPEECH_FILLER_VARIANTS": ["", "yes", "-1"],
    "SPEECH_ENDPOINT_MIN": ["", "abc", "0.1", "0.7", "nan", "inf"],
    "SPEECH_ENDPOINT_MAX": ["", "1.0", "4.5", "nan", "-inf"],
    "SPEECH_DIGIT_MIN": ["", "0.5", "3", "nan"],
    "SPEECH_DIGIT_MAX": ["", "1", "7", "inf"],
    "SPEECH_DIGIT_WINDOW": ["", "1", "61", "nan"],
    "SPEECH_FILLER_DELAY": ["", "0.1", "3.5", "nan", "inf"],
}


def test_unset_is_todays_behaviour():
    s = settings({})
    assert s == Settings() and s.endpointing == "fixed" and (s.endpoint_min, s.endpoint_max) == (0.3, 2.5)
    assert s.digit_pace is False and s.filler_variants is False and s.filler_delay == lines.FILLER_DELAY


def test_good_values_are_read():
    s = settings({"SPEECH_ENDPOINTING": "dynamic", "SPEECH_DIGIT_PACE": "1", "SPEECH_FILLER_VARIANTS": "1",
                  "SPEECH_ENDPOINT_MIN": "0.25", "SPEECH_DIGIT_MIN": "1.5", "SPEECH_DIGIT_MAX": "5", "SPEECH_FILLER_DELAY": "1"})
    assert (s.endpointing, s.digit_pace, s.filler_variants, s.endpoint_min, s.digit_min, s.digit_max, s.filler_delay) == (
        "dynamic", True, True, 0.25, 1.5, 5.0, 1.0)


@pytest.mark.parametrize("name,bad", [(n, b) for n, vs in BAD.items() for b in vs])
def test_a_bad_value_is_refused_and_never_echoed(name, bad):
    with pytest.raises(ValueError, match=name) as e:
        settings({name: bad})
    assert not bad or bad not in str(e.value).replace(name, "")


def test_digit_min_above_max_is_refused():
    with pytest.raises(ValueError, match="SPEECH_DIGIT_MIN"):
        settings({"SPEECH_DIGIT_MIN": "2.5", "SPEECH_DIGIT_MAX": "2.0"})


def test_settings_reads_the_process_environment_by_default(monkeypatch):
    monkeypatch.setenv("SPEECH_FILLER_DELAY", "1.5")
    assert pace.settings().filler_delay == 1.5
    assert not math.isnan(pace.settings().filler_delay)
