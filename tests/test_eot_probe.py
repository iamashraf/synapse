"""The offline end-of-turn probe's pure parts: the commit rule, the pause locator and the dynamic-mode floor. No model, no TTS."""
import numpy as np

from scripts.perf import eot_probe as e


def test_commit_takes_the_delay_the_score_picks_but_never_before_the_vad_end():
    assert e._commit(0.5, 0.48, 0.36, 0.3, 2.5) == 0.48  # done: min_delay 0.3 is under the VAD's end
    assert e._commit(0.2, 0.48, 0.36, 0.3, 2.5) == 2.5  # not done: the ceiling
    assert e._commit(0.36, 0.48, 0.36, 0.6, 2.0) == 0.6  # the threshold itself counts as done


def _speech(seconds):
    t = np.arange(int(seconds * e.RATE)) / e.RATE
    return (8000 * np.sin(2 * np.pi * 200 * t)).astype(np.int16)


def test_the_pause_locator_picks_the_quiet_run_near_the_fragment_length_or_none():
    a = np.concatenate([_speech(0.5), e.zeros(0.1), _speech(0.6), e.zeros(0.1), _speech(0.4)])
    first, second = int(0.5 * e.RATE), int(1.2 * e.RATE)
    assert e.gap_near(a, second)[0] == second
    assert e.gap_near(a, first)[0] == first
    assert e.gap_near(a, int(2.0 * e.RATE)) is None  # nothing within 30%


def test_dynamic_mode_learns_only_the_floor_and_the_ceiling_never_moves():
    rows = {name: (floors, ceiling) for name, floors, ceiling in e.dynamic_floors()}
    assert rows["no mid-turn pauses"][0][-1] == 0.3
    assert 0.45 < rows["one 0.6 s mid-turn pause per turn"][0][-1] < 0.6
    assert all(ceiling == 2.5 for _, ceiling in rows.values())
