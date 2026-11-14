"""The call-state entry point: the date-of-birth pepper comes from a mode-600 file, never an environment value."""
import pytest

from synapse.callstate.__main__ import make_app


def pepper_file(tmp_path, text="p" * 64, mode=0o600):
    p = tmp_path / "dob_pepper"
    p.write_text(text)
    p.chmod(mode)
    return p


def test_starts_with_the_date_of_birth_step_when_the_pepper_file_is_good(tmp_path, monkeypatch):
    monkeypatch.setenv("DOB_PEPPER_FILE", str(pepper_file(tmp_path)))
    assert make_app() is not None


def test_starts_without_the_date_of_birth_step_when_no_pepper_file_is_configured(monkeypatch):
    monkeypatch.delenv("DOB_PEPPER_FILE", raising=False)
    monkeypatch.setenv("DOB_PEPPER", "q" * 64)  # an environment value is never read
    assert make_app() is not None


@pytest.mark.parametrize("text,mode", [("short", 0o600), ("p" * 64, 0o644), ("", 0o600)])
def test_refuses_to_start_on_a_bad_pepper_file(tmp_path, monkeypatch, capsys, text, mode):
    monkeypatch.setenv("DOB_PEPPER_FILE", str(pepper_file(tmp_path, text, mode)))
    with pytest.raises(SystemExit) as e:
        make_app()
    assert "DOB_PEPPER_FILE" in str(e.value) and (not text or text not in str(e.value))  # the content is never echoed


def test_refuses_a_missing_pepper_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DOB_PEPPER_FILE", str(tmp_path / "nope"))
    with pytest.raises(SystemExit):
        make_app()


def test_env_pepper_is_ignored_when_a_file_is_set(tmp_path, monkeypatch):
    monkeypatch.setenv("DOB_PEPPER_FILE", str(pepper_file(tmp_path, "short")))
    monkeypatch.setenv("DOB_PEPPER", "q" * 64)
    with pytest.raises(SystemExit):
        make_app()
