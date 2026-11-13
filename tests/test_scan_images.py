"""scan_images.sh must not report "scanned" when Trivy itself fails. A fake podman on PATH stands in for the real one."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scan_images.sh"


def run(tmp_path, run_exit):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "podman"
    fake.write_text(f'#!/bin/sh\ncase "$1" in run) echo findings; exit {run_exit} ;; *) exit 0 ;; esac\n')
    fake.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "SCAN_OUT": str(tmp_path / "out")}
    return subprocess.run(["sh", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)


def test_a_trivy_failure_fails_the_script_and_names_the_image(tmp_path):
    r = run(tmp_path, 125)
    assert r.returncode == 1
    assert "scanned" not in r.stdout
    for image in ("python", "synapse-app", "synapse-livekit"):
        assert f"SCAN FAILED: {image}:" in r.stderr


def test_a_successful_scan_exits_zero(tmp_path):
    r = run(tmp_path, 0)
    assert r.returncode == 0, r.stderr
    assert "scanned synapse-app" in r.stdout
