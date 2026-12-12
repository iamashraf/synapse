"""policy M4 (P1): call-state turns strict identity on when TLS listeners run, and leaves plain HTTP lenient."""
import pytest

from synapse.callstate import __main__ as entry


@pytest.mark.parametrize("listeners, strict", [(["browser", "internal"], True), ([], False)])
def test_strict_identity_follows_the_tls_listeners(monkeypatch, listeners, strict):
    seen = {}
    monkeypatch.setattr(entry, "create_app", lambda **kw: seen.update(kw) or object())
    monkeypatch.setattr(entry, "build_listeners", lambda: listeners)
    monkeypatch.setattr(entry, "check_secret_env", lambda: None)
    monkeypatch.setattr(entry, "own_audit_dir", lambda: None)
    monkeypatch.setattr(entry, "policy_for", lambda app: None)
    monkeypatch.setattr(entry, "serve_tls", lambda *a: None)
    monkeypatch.setattr(entry, "serve", lambda *a, **kw: None)
    monkeypatch.delenv("DOB_PEPPER_FILE", raising=False)
    entry.main()
    assert seen == {"strict_identity": strict}


def test_the_pepper_path_passes_it_on_too(monkeypatch, tmp_path):
    seen = {}
    pepper = tmp_path / "pepper"
    pepper.write_text("p" * 40)
    pepper.chmod(0o600)
    monkeypatch.setattr(entry, "create_app", lambda **kw: seen.update(kw) or object())
    monkeypatch.setenv("DOB_PEPPER_FILE", str(pepper))
    entry.make_app(strict_identity=True)
    assert seen["strict_identity"] is True and seen["dob_pepper"] == "p" * 40
