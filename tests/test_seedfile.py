"""synapse/seedfile.py: the shared credentials file. Fakes and tmp dirs only."""
import os

import pytest

from synapse import seedfile
from synapse.seedfile import SeedFileError, forget, read_section_names, remove_section, write_section

A = [("console", "demo-admin", "fake-secret-aaaa")]
B = [("callstate", "demo-bob", "fake-secret-bbbb"), ("callstate", "demo-eve", "fake-secret-cccc")]


def mode(p):
    return os.stat(p).st_mode & 0o777


def test_creates_with_mode_0600_and_writes_the_section(tmp_path):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    assert mode(p) == 0o600 and p.read_text() == "[console]\nconsole\tdemo-admin\tfake-secret-aaaa\n"
    assert read_section_names(p) == ["console"]


def test_the_parent_directory_must_exist(tmp_path):
    with pytest.raises(SeedFileError):
        write_section(tmp_path / "no" / "seed.txt", "console", A)


@pytest.mark.parametrize("bad", [0o644, 0o640, 0o666, 0o400])
def test_refuses_an_existing_file_with_another_mode(tmp_path, bad):
    p = tmp_path / "seed.txt"
    p.write_text("[x]\n")
    p.chmod(bad)
    with pytest.raises(SeedFileError) as e:
        write_section(p, "console", A)
    assert p.read_text() == "[x]\n"


def test_refuses_a_symlink_and_a_directory(tmp_path):
    real = tmp_path / "real"
    real.write_text("")
    real.chmod(0o600)
    (tmp_path / "link").symlink_to(real)
    with pytest.raises(SeedFileError):
        write_section(tmp_path / "link", "console", A)
    with pytest.raises(SeedFileError):
        write_section(tmp_path, "console", A)


def test_other_sections_stay_byte_identical_on_replace_append_and_remove(tmp_path):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    write_section(p, "callstate", B)
    after_two = p.read_bytes()
    console_block = b"[console]\nconsole\tdemo-admin\tfake-secret-aaaa\n"
    callstate_block = after_two[len(console_block):]
    write_section(p, "console", [("console", "demo-admin", "fake-secret-new0")])
    assert p.read_bytes() == b"[console]\nconsole\tdemo-admin\tfake-secret-new0\n" + callstate_block
    write_section(p, "callstate", [("callstate", "demo-bob", "fake-secret-zzzz")])
    assert read_section_names(p) == ["console", "callstate"]
    remove_section(p, "console")
    assert p.read_bytes() == b"[callstate]\ncallstate\tdemo-bob\tfake-secret-zzzz\n" and mode(p) == 0o600
    remove_section(p, "nothing")  # absent: no error, no change
    assert read_section_names(p) == ["callstate"]


def test_text_before_the_first_section_is_kept(tmp_path):
    p = tmp_path / "seed.txt"
    p.write_text("# note\n[other]\nk\tn\ts\n")
    p.chmod(0o600)
    write_section(p, "console", A)
    assert p.read_text().startswith("# note\n[other]\nk\tn\ts\n[console]\n")


@pytest.mark.parametrize("entry", [("k", "n\nx", "s"), ("k", "n", "s\tt"), ("k\r", "n", "s"), ("", "n", "s"), ("k", "", "s"), ("k", "n", "")])
def test_refuses_bad_entries_and_leaves_the_file_alone(tmp_path, entry):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    before = p.read_bytes()
    with pytest.raises(SeedFileError) as e:
        write_section(p, "callstate", [entry])
    assert p.read_bytes() == before


def test_refuses_a_bad_section_name(tmp_path):
    for name in ("a b", "x]\n[y", "", "a\tb"):
        with pytest.raises(SeedFileError):
            write_section(tmp_path / "seed.txt", name, A)


def test_errors_name_no_content(tmp_path):
    p = tmp_path / "seed.txt"
    p.write_text("[x]\nk\tn\tTOPSECRETVALUE\n")
    p.chmod(0o644)
    with pytest.raises(SeedFileError) as e:
        write_section(p, "console", A)
    assert "TOPSECRETVALUE" not in str(e.value) and str(p) not in str(e.value)


def test_forget_removes_a_normal_file_and_truncates_when_unlink_fails(tmp_path, monkeypatch):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    assert forget(p) == "removed" and not p.exists()
    write_section(p, "console", A)
    monkeypatch.setattr(seedfile.os, "unlink", lambda *a: (_ for _ in ()).throw(OSError(16, "busy")))
    assert forget(p) == "truncated" and p.stat().st_size == 0
    assert forget(tmp_path / "absent") == "absent"


def test_forget_overwrites_before_it_lets_go(tmp_path, monkeypatch):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    seen = []
    real = os.ftruncate
    monkeypatch.setattr(seedfile.os, "ftruncate", lambda fd, n: (seen.append(os.pread(fd, 100, 0)), real(fd, n))[1])
    forget(p)
    assert seen and set(seen[0]) == {0}  # zero bytes were written over the content first
