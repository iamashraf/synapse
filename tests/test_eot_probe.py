"""scripts/eot_probe.py: the detector's input window, without the model."""
import numpy as np

from scripts.eot_probe import RATE, window


def test_the_window_trims_the_tail_adds_the_librarys_silence_and_keeps_the_last_samples():
    speech = np.full(RATE, 1000, np.int16)
    pcm = np.concatenate([speech, np.zeros(RATE // 2, np.int16)])  # a TTS clip's own half second of quiet
    got = window(pcm, 19200)
    assert len(got) == 19200
    assert np.all(got[-int(0.2 * RATE):] == 0) and got[-int(0.2 * RATE) - 1] == 1000  # exactly 0.2 s of silence
    assert len(window(np.full(100, 1000, np.int16), 19200)) == 100 + int(0.2 * RATE)  # short clips are not padded here: predict pads
