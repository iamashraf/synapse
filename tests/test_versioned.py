import os

import pytest

from synapse import versioned
from synapse.prompts import registry, states


def test_write_atomic_leaves_no_temp_file_on_error(tmp_path, monkeypatch):
    target = tmp_path / "x.json"
    target.write_bytes(b"old")

    def boom(fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError):
        versioned.write_atomic(target, b"new")
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_write_atomic_replaces(tmp_path):
    versioned.write_atomic(tmp_path / "a", b"1")
    versioned.write_atomic(tmp_path / "a", b"2")
    assert (tmp_path / "a").read_bytes() == b"2"


def test_prompts_still_import_helpers():
    assert states._write_atomic is versioned.write_atomic
    assert states._stamp is versioned.stamp
    assert states.utcnow is versioned.utcnow
    assert registry._no_duplicate_keys is versioned.no_duplicate_keys
    assert registry._Strict is versioned._Strict
    assert registry.Transition is versioned.Transition


def test_duplicate_keys_refused():
    with pytest.raises(ValueError, match="duplicate key"):
        versioned.no_duplicate_keys([("a", 1), ("a", 2)])
