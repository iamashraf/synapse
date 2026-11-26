"""deploy/secret-env.sh: the FALLBACK wrapper for images with no NAME_FILE support (Langfuse web and worker)."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DUMMY = "dummy-not-a-secret"


def run(tmp_path, env, *cmd):
    base = {"PATH": "/usr/bin:/bin", "SECRET_ENV_ROOT": str(tmp_path)}
    return subprocess.run(["sh", str(ROOT / "deploy/secret-env.sh"), *cmd], env={**base, **env}, capture_output=True, text=True)


def secret(tmp_path, name="s", content=DUMMY + "\n"):
    p = tmp_path / name
    p.write_text(content)
    p.chmod(0o600)
    return str(p)


def test_exports_the_value_drops_the_file_var_and_execs(tmp_path):
    r = run(tmp_path, {"SALT_FILE": secret(tmp_path), "SSL_CERT_FILE": "/elsewhere/ca.crt"}, "sh", "-c", 'printf "%s|%s|%s" "$SALT" "${SALT_FILE-unset}" "${SSL_CERT-unset}"')
    assert r.returncode == 0, r.stderr
    assert r.stdout == f"{DUMMY}|unset|unset"  # a _FILE outside the secrets root is left alone


def test_both_set_missing_and_empty_refuse_without_the_value(tmp_path):
    for env in ({"SALT_FILE": secret(tmp_path), "SALT": "plain"}, {"SALT_FILE": str(tmp_path / "absent")},
                {"SALT_FILE": secret(tmp_path, "e", "")}, {"SALT_FILE": secret(tmp_path, "n", "\n")}):
        r = run(tmp_path, env, "true")
        assert r.returncode != 0 and "SALT" in r.stderr and DUMMY not in r.stderr + r.stdout, env


def test_no_trace_mode():
    text = (ROOT / "deploy/secret-env.sh").read_text()
    assert "set -x" not in text.replace("No `set -x`", "") and 'exec "$@"' in text
