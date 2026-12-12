import subprocess

from scripts.merge_audit import absent


def run(cwd, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True, capture_output=True)


def test_an_edit_lost_to_a_shim_is_reported_and_a_kept_edit_is_not(tmp_path, monkeypatch):
    run(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "rules.py").write_text("def refuse(x):\n    return None\n")
    (tmp_path / "other.py").write_text("x = 1\n")
    run(tmp_path, "add", "-A"), run(tmp_path, "commit", "-qm", "base")
    run(tmp_path, "checkout", "-qb", "feat")
    (tmp_path / "rules.py").write_text("def refuse(x):\n    if x > limit_for_this_caller:\n        return 'too high'\n    return None\n")
    (tmp_path / "other.py").write_text("x = 1\nkept_line_from_branch = 2\n")
    run(tmp_path, "commit", "-qam", "branch edits")
    run(tmp_path, "checkout", "-q", "main")
    (tmp_path / "rules.py").write_text("from policy import refuse\n")  # the shim: the function moved away
    (tmp_path / "policy.py").write_text("def refuse(x):\n    return None\n")
    run(tmp_path, "add", "-A"), run(tmp_path, "commit", "-qm", "move")
    run(tmp_path, "merge", "-q", "--no-ff", "-m", "merge", "feat", "-X", "ours")
    monkeypatch.chdir(tmp_path)
    assert absent("feat") == {"rules.py": ["if x > limit_for_this_caller:", "return 'too high'"]}


def test_a_binary_file_in_the_diff_does_not_crash(tmp_path, monkeypatch):
    run(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.py").write_text("x = 1\n")
    run(tmp_path, "add", "-A"), run(tmp_path, "commit", "-qm", "base")
    run(tmp_path, "checkout", "-qb", "feat")
    (tmp_path / "a.wav").write_bytes(b"RIFF\x00\xff\xfe\x80\x81\x00")
    run(tmp_path, "add", "-A"), run(tmp_path, "commit", "-qm", "wav")
    run(tmp_path, "checkout", "-q", "main")
    run(tmp_path, "merge", "-q", "--no-ff", "-m", "merge", "feat")
    monkeypatch.chdir(tmp_path)
    assert absent("feat") == {}


def test_an_unknown_branch_fails_instead_of_a_clean_pass(tmp_path, monkeypatch):
    import pytest
    run(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.py").write_text("x = 1\n")
    run(tmp_path, "add", "-A"), run(tmp_path, "commit", "-qm", "base")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        absent("no-such-branch", ours="HEAD")
    assert "merge-base" in str(e.value)
