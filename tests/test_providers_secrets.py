import os
import pickle

import pytest

from synapse.providers.config import ConfigError
from synapse.providers.secrets import Redacted, read_secret_bytes, read_secret_file


def key_file(tmp_path, content="sk-SENTINEL\n", mode=0o600, name="key"):
    p = tmp_path / name
    p.write_text(content)
    os.chmod(p, mode)
    return p


def test_reads_a_mode_600_file(tmp_path):
    assert read_secret_file(str(key_file(tmp_path)), entry="e").reveal() == "sk-SENTINEL"


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o666, 0o660])
def test_group_or_other_readable_refused(tmp_path, mode):
    with pytest.raises(ConfigError):
        read_secret_file(str(key_file(tmp_path, mode=mode)), entry="e")


def test_missing_empty_oversize_symlink_directory_refused(tmp_path):
    good = key_file(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(good)
    d = tmp_path / "dir"
    d.mkdir(mode=0o700)
    for p in (tmp_path / "none", key_file(tmp_path, "", name="empty"), key_file(tmp_path, "x" * 4097, name="big"),
              key_file(tmp_path, " \n", name="blank"), link, d):
        with pytest.raises(ConfigError):
            read_secret_file(str(p), entry="e")


def test_exactly_4096_bytes_is_allowed(tmp_path):
    assert len(read_secret_file(str(key_file(tmp_path, "k" * 4096)), entry="e").reveal()) == 4096


def test_redacted_never_prints():
    r = Redacted("sk-SENTINEL")
    assert "SENTINEL" not in f"{r} {r!r} {[r]} {r:>20} {ConfigError(str(r))} {{'k': {r}}}"
    with pytest.raises(TypeError):
        pickle.dumps(r)
    assert r == Redacted("sk-SENTINEL") and r != Redacted("other") and r != "sk-SENTINEL"
    assert r.reveal() == "sk-SENTINEL"


def test_error_names_entry_and_path_not_content(tmp_path):
    p = key_file(tmp_path, mode=0o644)
    with pytest.raises(ConfigError) as e:
        read_secret_file(str(p), entry="openai-main")
    assert "openai-main" in str(e.value) and str(p) in str(e.value) and "SENTINEL" not in str(e.value)


def test_file_not_owned_by_running_user_refused(tmp_path, monkeypatch):
    p = key_file(tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(p).st_uid + 1)
    for read in (read_secret_file, read_secret_bytes):
        with pytest.raises(ConfigError) as e:
            read(str(p), entry="openai-main")
        assert "not owned by the running user" in str(e.value)
        assert "openai-main" in str(e.value) and str(p) in str(e.value) and "SENTINEL" not in str(e.value)


def test_pepper_bytes_round_trip_exactly(tmp_path):
    raw = bytes(range(256)) * 4  # arbitrary bytes, incl. whitespace edges, invalid UTF-8, NUL
    p = tmp_path / "pepper"
    p.write_bytes(raw)
    os.chmod(p, 0o600)
    assert read_secret_bytes(str(p), entry="pepper") == raw


def test_binary_file_refused_by_text_reader_and_not_echoed(tmp_path):
    p = tmp_path / "bin"
    p.write_bytes(b"\xff\xfeSENTINEL\x80")
    os.chmod(p, 0o600)
    with pytest.raises(ConfigError) as e:
        read_secret_file(str(p), entry="e")
    assert "not valid UTF-8" in str(e.value) and "SENTINEL" not in str(e.value) and "\ufffd" not in str(e.value)


def test_bytes_reader_keeps_checks_and_size_bounds(tmp_path):
    for name, content, mode in (("empty", b"", 0o600), ("big", b"x" * 4097, 0o600), ("open", b"abc", 0o644)):
        p = tmp_path / name
        p.write_bytes(content)
        os.chmod(p, mode)
        with pytest.raises(ConfigError):
            read_secret_bytes(str(p), entry="e")


def test_file_growing_after_fstat_is_refused(tmp_path, monkeypatch):
    p = key_file(tmp_path, content="x" * 10)
    real_read = os.read
    monkeypatch.setattr(os, "read", lambda fd, n: b"x" * (n))  # 4097 bytes though fstat said 10
    with pytest.raises(ConfigError):
        read_secret_bytes(str(p), entry="e")
    monkeypatch.setattr(os, "read", real_read)


def test_decode_failure_keeps_no_raw_bytes_in_context(tmp_path):
    p = tmp_path / "bin"
    p.write_bytes(b"\xff\xfeSENTINEL")
    os.chmod(p, 0o600)
    with pytest.raises(ConfigError) as e:
        read_secret_file(str(p), entry="e")
    assert e.value.__context__ is None and e.value.__cause__ is None
