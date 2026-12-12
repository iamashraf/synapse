import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from cryptography import x509

from synapse.pki import leafhours

REPO = Path(__file__).resolve().parent.parent
PKI = REPO / "scripts" / "pki.py"


def run_pki(tmp: Path, *args: str):
    env = {k: v for k, v in os.environ.items() if k != "SYNAPSE_PKI_LEAF_HOURS"}
    env["SYNAPSE_PKI_DIR"] = str(tmp)
    return subprocess.run([sys.executable, str(PKI), *args], env=env, capture_output=True, text=True, cwd=REPO)


def leaf_span(tmp: Path) -> timedelta:
    c = x509.load_pem_x509_certificate((tmp / "live/tts-client/tls.crt").read_bytes())
    return c.not_valid_after_utc - c.not_valid_before_utc


def test_write_then_read_roundtrip_mode_600(tmp_path):
    root = tmp_path / "pki"
    leafhours.write_leaf_hours(root, 336)
    assert leafhours.read_leaf_hours(root) == "336"
    assert leafhours.leaf_hours_path(root).stat().st_mode & 0o777 == 0o600
    assert root.stat().st_mode & 0o777 == 0o700
    assert leafhours.read_leaf_hours(tmp_path / "none") is None


@pytest.mark.parametrize("bad", [8, 721])
def test_write_rejects_out_of_range(tmp_path, bad):
    with pytest.raises(ValueError, match="9 to 720"):
        leafhours.write_leaf_hours(tmp_path, bad)


def test_env_wins_over_file_and_file_wins_over_default(tmp_path):
    leafhours.write_leaf_hours(tmp_path, 336)
    env = {"SYNAPSE_PKI_LEAF_HOURS": "48"}
    assert leafhours.apply_to_env(tmp_path, env) == "env" and env["SYNAPSE_PKI_LEAF_HOURS"] == "48"
    env = {"SYNAPSE_PKI_LEAF_HOURS": ""}
    assert leafhours.apply_to_env(tmp_path, env) == "file" and env["SYNAPSE_PKI_LEAF_HOURS"] == "336"
    env = {}
    assert leafhours.apply_to_env(tmp_path / "empty", env) == "default" and env == {}


def test_pki_py_uses_the_file(tmp_path):
    plain, filed = tmp_path / "a", tmp_path / "b"
    for root, hours in ((plain, None), (filed, 336)):
        if hours:
            leafhours.write_leaf_hours(root, hours)
        assert run_pki(root, "init").returncode == 0
        assert run_pki(root, "renew").returncode == 0
    assert abs(leaf_span(filed) - timedelta(hours=336)) <= timedelta(minutes=6)
    assert abs(leaf_span(plain) - timedelta(hours=24)) <= timedelta(minutes=6)


def test_a_bad_file_stops_with_one_message(tmp_path):
    (tmp_path / "leaf_hours").write_text("abc")
    r = run_pki(tmp_path, "renew")
    assert r.returncode == 1
    assert "SYNAPSE_PKI_LEAF_HOURS" in r.stderr and "Traceback" not in r.stderr
    assert len(r.stderr.strip().splitlines()) == 1


def test_importing_scripts_pki_ignores_the_leaf_hours_file(tmp_path):
    leafhours.write_leaf_hours(tmp_path, 336)
    code = (
        "import os; os.environ.pop('SYNAPSE_PKI_LEAF_HOURS', None); before = dict(os.environ)\n"
        "import scripts.pki\n"
        "from synapse.pki import spec\n"
        "assert spec.LEAF_LIFETIME.total_seconds() == 24 * 3600\n"
        "assert dict(os.environ) == before\n"
    )
    env = {**os.environ, "SYNAPSE_PKI_DIR": str(tmp_path)}
    env.pop("SYNAPSE_PKI_LEAF_HOURS", None)
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=REPO)
    assert r.returncode == 0, r.stderr


def test_check_message_points_at_the_cli():
    assert "synapse rotate ca" in PKI.read_text()
    assert "restart the stack so renew --switch-issuer runs" not in PKI.read_text()


def test_a_lifetime_given_only_in_the_environment_survives_a_renewer_without_it(tmp_path):
    env = {**os.environ, "SYNAPSE_PKI_DIR": str(tmp_path), "SYNAPSE_PKI_LEAF_HOURS": "336"}
    run = lambda *a, **extra: subprocess.run([sys.executable, str(PKI), *a], env={**env, **extra}, capture_output=True, text=True, cwd=REPO)  # noqa: E731
    assert run("init").returncode == 0
    assert run("renew").returncode == 0
    assert leafhours.read_leaf_hours(tmp_path) == "336"
    assert run_pki(tmp_path, "renew", "--force").returncode == 0
    assert abs(leaf_span(tmp_path) - timedelta(hours=336)) <= timedelta(minutes=6)
    assert run("renew", SYNAPSE_PKI_LEAF_HOURS="48").returncode == 0
    assert leafhours.read_leaf_hours(tmp_path) == "336"


@pytest.mark.parametrize("bad", ["abc", "8", "721", "nan"])
def test_a_bad_variable_stops_with_one_message_and_records_nothing(tmp_path, bad):
    env = {**os.environ, "SYNAPSE_PKI_DIR": str(tmp_path), "SYNAPSE_PKI_LEAF_HOURS": bad}
    r = subprocess.run([sys.executable, str(PKI), "renew"], env=env, capture_output=True, text=True, cwd=REPO)
    assert r.returncode == 1 and len(r.stderr.strip().splitlines()) == 1 and "SYNAPSE_PKI_LEAF_HOURS" in r.stderr
    assert not leafhours.leaf_hours_path(tmp_path).exists()


def test_atomic_write_syncs_the_file_before_the_rename(tmp_path, monkeypatch):
    from synapse.pki import store
    seen = []
    monkeypatch.setattr(store.os, "fsync", lambda fd: seen.append(fd))
    store.atomic_write(tmp_path / "f", b"x")
    assert len(seen) == 1 and (tmp_path / "f").read_bytes() == b"x"


def test_leaf_lifetime_uses_the_one_hours_rule():
    from synapse.pki.spec import leaf_lifetime
    assert leaf_lifetime("48") == timedelta(hours=48)
    for bad in ("8", "721", "abc"):
        with pytest.raises(ValueError):
            leaf_lifetime(bad)
