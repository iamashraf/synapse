import os

import numpy as np
import pytest

from synapse.callstate.voiceprints import VoicePrints, read_key_file
from synapse.voiceprint import EMBEDDING_DIM

KEY = bytes(range(32))


def unit(i):
    v = np.zeros(EMBEDDING_DIM)
    v[i] = 1.0
    return v


@pytest.fixture
def files(tmp_path):
    key = tmp_path / "key"
    key.write_bytes(KEY)
    key.chmod(0o600)
    return tmp_path / "seed.bin", key


def test_round_trip_and_score(files):
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    assert oct(seed.stat().st_mode & 0o777) == "0o600"
    vp = VoicePrints.load(seed, key)
    assert vp.has("C1001") and not vp.has("C1002")
    assert vp.score("C1001", unit(0)) == pytest.approx(1.0) and vp.score("C1001", unit(1)) == pytest.approx(0.0)
    assert vp.score("C1002", unit(0)) is None


def test_template_digits_not_in_file_bytes(files):
    seed, _ = files
    t = np.random.default_rng(1).normal(size=EMBEDDING_DIM)
    VoicePrints({"C1001": t}).save(seed, KEY)
    raw = seed.read_bytes()
    assert b"C1001" not in raw and str(float(t[0] / np.linalg.norm(t)))[:8].encode() not in raw


def test_tampered_byte_refused(files):
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    b = bytearray(seed.read_bytes())
    b[-20] ^= 1
    seed.write_bytes(bytes(b))
    with pytest.raises(ValueError):
        VoicePrints.load(seed, key)


def test_wrong_key_refused(files, tmp_path):
    seed, _ = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    other = tmp_path / "other"
    other.write_bytes(b"\x01" * 32)
    other.chmod(0o600)
    with pytest.raises(ValueError):
        VoicePrints.load(seed, other)


def test_plaintext_json_seed_refused(files):
    seed, key = files
    seed.write_text('{"C1001": [%s]}' % ",".join(["0.1"] * EMBEDDING_DIM))
    seed.chmod(0o600)
    with pytest.raises(ValueError):
        VoicePrints.load(seed, key)


def test_no_key_file_refused(files):
    seed, _ = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    with pytest.raises(ValueError):
        VoicePrints.load(seed, None)


def test_nonce_differs_between_rewrites(files):
    seed, _ = files
    vp = VoicePrints({"C1001": unit(0)})
    vp.save(seed, KEY)
    a = seed.read_bytes()
    vp.save(seed, KEY)
    b = seed.read_bytes()
    assert a[4:16] != b[4:16] and a != b


def test_key_file_mode_644_refused(files):
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    key.chmod(0o644)
    with pytest.raises(ValueError, match="owner only"):
        VoicePrints.load(seed, key)


def test_seed_mode_644_refused(files):
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    seed.chmod(0o644)
    with pytest.raises(ValueError, match="owner only"):
        VoicePrints.load(seed, key)


def test_hex_key_accepted_and_bad_key_refused(tmp_path):
    k = tmp_path / "k"
    k.write_text(KEY.hex() + "\n")
    k.chmod(0o600)
    assert read_key_file(k) == KEY
    k.write_text("abcd")
    with pytest.raises(ValueError):
        read_key_file(k)


def test_bad_template_refused():
    for bad in (np.zeros(EMBEDDING_DIM), np.ones(255), np.full(EMBEDDING_DIM, np.inf)):
        with pytest.raises(ValueError):
            VoicePrints({"C1001": bad})


def test_no_export_and_repr_shows_a_count():
    vp = VoicePrints({"C1001": unit(0)})
    assert {n for n in dir(vp) if not n.startswith("_")} <= {"has", "score", "delete", "load", "save", "path", "enrol"}  # enrol takes vectors in and returns nothing: no way out
    assert repr(vp) == "VoicePrints(1 customers)" and "C1001" not in repr(vp)


def test_delete_rewrites_the_file_atomically_mode_600(files):
    seed, key = files
    VoicePrints({"C1001": unit(0), "C1002": unit(1)}).save(seed, KEY)
    vp = VoicePrints.load(seed, key)
    assert vp.delete("C1001") and not vp.delete("C1001")
    again = VoicePrints.load(seed, key)
    assert not again.has("C1001") and again.has("C1002")
    assert oct(seed.stat().st_mode & 0o777) == "0o600" and [p.name for p in seed.parent.iterdir() if p.name.startswith(".vp-")] == []


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_crash_mid_rewrite_leaves_the_old_store_whole(files, monkeypatch, step):
    """The erasure's rewrite: a failed fsync or rename keeps the old sealed file, the template in memory and no temp file."""
    seed, key = files
    VoicePrints({"C1001": unit(0), "C1002": unit(1)}).save(seed, KEY)
    before = seed.read_bytes()
    vp = VoicePrints.load(seed, key)

    def boom(*a, **kw):
        raise OSError("disk")
    monkeypatch.setattr(os, step, boom)
    with pytest.raises(OSError):
        vp.delete("C1001")
    monkeypatch.undo()
    assert seed.read_bytes() == before and vp.has("C1001") and VoicePrints.load(seed, key).has("C1001")
    assert [p.name for p in seed.parent.iterdir() if p.name.startswith(".vp-")] == []
