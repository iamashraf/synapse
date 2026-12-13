"""scripts/build_images.sh stages the tts model files from a symlinked models/ and checks them before any podman step (fake uv, git, podman on PATH)."""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FILES = {"kokoro-v1.0.onnx": b"onnx bytes", "voices-v1.0.bin": b"voices bytes"}
# the tts call hashes its kokoro build context into the log (the script removes the dir on exit), then fails so livekit is never reached
PODMAN = """#!/bin/sh
echo "podman $*" >> "$LOG"
for a in "$@"; do case "$a" in kokoro=*) d="${a#kokoro=}"; (cd "$d" && shasum -a 256 *) >> "$LOG"; echo "dir $d" >> "$LOG"; exit 3;; esac; done
exit 0
"""


def _shim(d: Path, name: str, body: str) -> None:
    (d / name).write_text(body)
    (d / name).chmod(0o755)


def _tree(tmp_path: Path, files: dict[str, bytes], manifest_sha: dict[str, str] | None = None, podman: str = PODMAN, **extra: str) -> tuple[Path, dict]:
    root, store, bin_ = tmp_path / "repo", tmp_path / "archive" / "models", tmp_path / "bin"
    for d in (root / "scripts", root / "deploy" / "tts", root / ".venv" / "bin", store, bin_):
        d.mkdir(parents=True)
    shutil.copy(REPO / "scripts/build_images.sh", root / "scripts")
    shutil.copy(REPO / "scripts/verify_manifest.py", root / "scripts")
    _shim(root / "scripts", "app_src_id.sh", "#!/bin/sh\necho src\n")
    (root / ".venv/bin/python").symlink_to(sys.executable)
    for lock in ("deploy/requirements.lock", "deploy/requirements-langgraph.lock", "deploy/tts/requirements.lock"):
        (root / lock).write_text("")
    for name, data in files.items():
        (store / name).write_bytes(data)
    (root / "models").symlink_to(store)  # the layout that broke: models/ points outside the build context
    sha = manifest_sha or {n: hashlib.sha256(b).hexdigest() for n, b in FILES.items()}
    (root / "deploy/manifest.toml").write_text("".join(
        f'[[file]]\nname = "{n}"\npath = "models/{n}"\nsha256 = "{h}"\nformat_checked = "test"\napproved = true\n\n' for n, h in sha.items()))
    _shim(bin_, "podman", podman)
    _shim(bin_, "uv", "#!/bin/sh\nexit 0\n")  # an empty export equals the empty lock files
    _shim(bin_, "git", "#!/bin/sh\nexit 0\n")
    log = tmp_path / "podman.log"
    env = {**os.environ, "PATH": f"{bin_}:/usr/bin:/bin", "LOG": str(log), "LIVEKIT_SRC": str(tmp_path), **extra}
    r = subprocess.run(["sh", str(root / "scripts/build_images.sh")], env=env, capture_output=True, text=True, timeout=60)
    return r, (log.read_text() if log.exists() else "")


def test_symlinked_models_are_staged_as_the_kokoro_context_with_their_manifest_hashes(tmp_path):
    r, log = _tree(tmp_path, FILES)
    assert r.returncode == 3, r.stderr  # the fake podman's tts exit, so app ran and the tts build was reached
    for name, data in FILES.items():
        assert f"{hashlib.sha256(data).hexdigest()}  {name}" in log
    tts = next(line for line in log.splitlines() if "-t synapse-tts" in line)
    assert "--build-context kokoro=" in tts
    assert not Path(log.split("dir ")[1].strip()).exists()  # the staged dir is removed on exit


def test_a_missing_model_file_fails_before_any_podman_step(tmp_path):
    r, log = _tree(tmp_path, {"kokoro-v1.0.onnx": FILES["kokoro-v1.0.onnx"]})
    assert r.returncode == 1 and "models/voices-v1.0.bin is missing" in r.stderr and "fetch_models.py" in r.stderr
    assert log == ""


def test_a_hash_mismatch_fails_before_any_podman_step(tmp_path):
    r, log = _tree(tmp_path, FILES, {**{n: hashlib.sha256(b).hexdigest() for n, b in FILES.items()}, "voices-v1.0.bin": "0" * 64})
    assert r.returncode == 1 and "sha256 mismatch: voices-v1.0.bin" in r.stderr and "nothing built" in r.stderr
    assert log == ""


def test_the_fork_livekit_image_is_built_only_in_quic_mode(tmp_path):
    ok = '#!/bin/sh\necho "podman $*" >> "$LOG"\n'
    r, log = _tree(tmp_path / "default", FILES, podman=ok, STACK_QUIC="0")
    assert r.returncode == 0, r.stderr
    assert "-t synapse-tts" in log and "synapse-livekit" not in log  # the default stack pulls stock LiveKit
    r, log = _tree(tmp_path / "quic", FILES, podman=ok, STACK_QUIC="1")
    assert r.returncode == 0, r.stderr
    assert "-t synapse-livekit" in log
