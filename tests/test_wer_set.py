import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import wer_set  # noqa: E402

SR = 16000


def tone(secs):
    t = np.arange(int(SR * secs)) / SR
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def test_cut_call_drops_100_to_300_ms_each_end():
    rng = np.random.default_rng(1)
    for _ in range(20):
        x = tone(2.0)
        lost = len(x) - len(wer_set.cut_call(x, rng))
        assert 2 * 0.1 * SR <= lost <= 2 * 0.3 * SR


def test_cut_call_keeps_short_clips_nonempty():
    assert len(wer_set.cut_call(tone(0.5), np.random.default_rng(1))) > 0


def test_leading_silence_is_1500_ms():
    x = tone(0.5)
    y = wer_set.after_silence(x)
    assert len(y) == len(x) + int(1.5 * SR) and not y[: int(1.5 * SR)].any()


def test_degrade_changes_length_by_speed_and_is_seeded():
    x = tone(1.0)
    a = wer_set.degrade(x, np.random.default_rng(5))
    b = wer_set.degrade(x, np.random.default_rng(5))
    assert np.array_equal(a, b)
    assert abs(len(a) / len(x) - 1 / 0.9) < 0.01 or abs(len(a) / len(x) - 1 / 1.15) < 0.01
    assert np.abs(a).max() <= 1.0


def test_derive_is_deterministic_and_covers_tiers():
    items = [{"id": "yes_no-01", "ref_words": ["yes"]}, {"id": "sentence-01", "ref_words": "i lost my debit card".split()}]
    clean = {i["id"]: tone(1.0) for i in items}
    a = wer_set.derive(items, clean, seed=3)
    b = wer_set.derive(items, clean, seed=3)
    assert [(t, n, i) for t, n, i, _ in a] == [(t, n, i) for t, n, i, _ in b]
    assert all(np.array_equal(x[3], y[3]) for x, y in zip(a, b))
    tiers = {t for t, *_ in a}
    assert tiers == {"say-degraded", "call-cut"}
    assert sorted(n for t, n, *_ in a if t == "call-cut") == ["sentence-01", "yes_no-01", "yes_no-01-sil"]


def test_kokoro_is_skipped_when_not_importable(monkeypatch):
    monkeypatch.setattr(wer_set, "have_kokoro", lambda: False)
    assert wer_set.kokoro_tier([{"id": "a", "say_text": "yes"}], Path("/nonexistent")) == []


def test_owner_clips_become_the_owner_voice_tier_and_a_stray_file_stops_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(wer_set, "OUT", tmp_path / "out")
    d = tmp_path / "mine"
    d.mkdir()
    wer_set.write_wav(d / "card_last4-01.wav", tone(1.0))
    items = [{"id": "card_last4-01"}]
    assert wer_set.owner_tier(items, d) == [{"clip": "clips/owner-voice/card_last4-01.wav", "item": "card_last4-01", "tier": "owner-voice"}]
    wer_set.write_wav(d / "other.wav", tone(1.0))
    with pytest.raises(SystemExit, match="not an item id"):
        wer_set.owner_tier(items, d)
