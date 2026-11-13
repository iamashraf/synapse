import os
import pickle

import pytest

from synapse.providers.config import ConfigError
from synapse.providers.secrets import Redacted, read_secret_file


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
