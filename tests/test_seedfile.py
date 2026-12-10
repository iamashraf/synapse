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
    remove_section(p, "nothing")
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
    assert seen and set(seen[0]) == {0}



import errno
import fcntl
import threading


def _fail_after_partial(monkeypatch):
    real = os.write

    def bad(fd, data):
        real(fd, data[: max(1, len(data) // 2)])
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(seedfile.os, "write", bad)


def _leftovers(tmp_path):
    return [f.name for f in tmp_path.iterdir() if f.name != "seed.txt"]


def test_a_failed_write_leaves_the_old_content_and_no_temp_file(tmp_path, monkeypatch):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    before = p.read_bytes()
    _fail_after_partial(monkeypatch)
    with pytest.raises(SeedFileError):
        write_section(p, "callstate", B)
    assert p.read_bytes() == before and _leftovers(tmp_path) == [] and mode(p) == 0o600


def test_a_successful_write_is_a_rename_with_mode_0600_and_no_temp_file(tmp_path):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    ino = p.stat().st_ino
    write_section(p, "callstate", B)
    assert p.stat().st_ino != ino and mode(p) == 0o600 and _leftovers(tmp_path) == []


@pytest.fixture
def busy_replace(monkeypatch):
    def refuse(*a):
        raise OSError(errno.EBUSY, "busy")
    monkeypatch.setattr(seedfile.os, "replace", refuse)


def test_in_place_fallback_writes_when_rename_is_refused(tmp_path, busy_replace):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    ino = p.stat().st_ino
    write_section(p, "callstate", B)
    assert read_section_names(p) == ["console", "callstate"] and p.stat().st_ino == ino
    assert mode(p) == 0o600 and _leftovers(tmp_path) == []


def test_in_place_fallback_rolls_back_on_a_failed_write(tmp_path, monkeypatch):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    before = p.read_bytes()
    monkeypatch.setattr(seedfile.os, "replace", lambda *a: (_ for _ in ()).throw(OSError(errno.EBUSY, "busy")))
    real, calls = os.write, []

    def bad(fd, data):
        if not calls:
            calls.append(1)
            real(fd, data[: len(data) // 2])
            raise OSError(errno.ENOSPC, "full")
        return real(fd, data)

    monkeypatch.setattr(seedfile.os, "write", bad)
    with pytest.raises(SeedFileError) as e:
        write_section(p, "callstate", B)
    assert p.read_bytes() == before and _leftovers(tmp_path) == [] and "fake-secret" not in str(e.value)


def test_the_lock_times_out_with_a_path_free_error(tmp_path, monkeypatch):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    monkeypatch.setattr(seedfile, "LOCK_TIMEOUT", 0.2)
    holder = os.open(p, os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        with pytest.raises(SeedFileError) as e:
            write_section(p, "callstate", B)
        assert str(p) not in str(e.value)
    finally:
        os.close(holder)
    write_section(p, "callstate", B)


def test_a_waiting_writer_does_not_lose_the_other_writers_section(tmp_path):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)

    def spin(name):
        for i in range(15):
            write_section(p, name, [(name, "n", f"fake-secret-{i}")])

    ts = [threading.Thread(target=spin, args=(n,)) for n in ("one", "two", "three")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(read_section_names(p)) == ["console", "one", "three", "two"]


def test_a_writer_whose_file_was_replaced_before_its_check_starts_over(tmp_path, monkeypatch):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    real, raced = seedfile._lock, []

    def lock(fd):  # another writer replaces the file after this one opened it and before it holds the lock
        if not raced:
            raced.append(1)
            write_section(p, "one", [("one", "n", "fake-secret-1")])
        return real(fd)
    monkeypatch.setattr(seedfile, "_lock", lock)
    write_section(p, "two", [("two", "n", "fake-secret-2")])
    assert raced and sorted(read_section_names(p)) == ["console", "one", "two"]


def test_refuses_a_hard_linked_file(tmp_path):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    os.link(p, tmp_path / "other")
    with pytest.raises(SeedFileError):
        write_section(p, "callstate", B)
    with pytest.raises(SeedFileError):
        read_section_names(p)


def test_refuses_a_group_or_other_writable_parent_unless_sticky(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    p = d / "seed.txt"
    write_section(p, "console", A)
    for m in (0o770, 0o702, 0o777):
        d.chmod(m)
        with pytest.raises(SeedFileError):
            write_section(p, "callstate", B)
    d.chmod(0o1777)
    write_section(p, "callstate", B)
    d.chmod(0o700)


def test_invalid_utf8_is_a_path_free_error_with_no_content(tmp_path):
    p = tmp_path / "seed.txt"
    p.write_bytes(b"[x]\nk\tn\tTOPSECRET\xff\xfe\n")
    p.chmod(0o600)
    for fn in (lambda: write_section(p, "console", A), lambda: read_section_names(p), lambda: remove_section(p, "x")):
        with pytest.raises(SeedFileError) as e:
            fn()
        assert "TOPSECRET" not in str(e.value) and str(p) not in str(e.value) and e.value.__cause__ is None
    assert b"TOPSECRET" in p.read_bytes()


def test_write_text_0600_replaces_whole_content_with_the_same_checks(tmp_path):
    p = tmp_path / "roster.md"
    seedfile.write_text_0600(p, "a\n")
    seedfile.write_text_0600(p, "b\n")
    assert p.read_text() == "b\n" and mode(p) == 0o600 and seedfile.read_text(p) == "b\n"
    p.chmod(0o644)
    with pytest.raises(SeedFileError):
        seedfile.write_text_0600(p, "c\n")


def test_a_file_replaced_while_waiting_is_not_called_hard_linked(tmp_path):
    p = tmp_path / "seed.txt"
    write_section(p, "console", A)
    fd = os.open(p, os.O_RDWR)
    try:
        write_section(p, "callstate", B)  # replaces the inode the fd holds, leaving it with 0 links
        assert os.fstat(fd).st_nlink == 0
        with pytest.raises(seedfile._Replaced):  # the retry signal, never the hard-link refusal
            seedfile._check_fd(fd)
    finally:
        os.close(fd)
