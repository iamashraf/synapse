"""Commit a registry change. Argument lists only, no shell: the message carries free text."""
import os
import subprocess
from pathlib import Path

from synapse.prompts.states import Change


def commit_change(change: Change, repo: Path | None = None) -> None:
    """Stage exactly the change's files and commit them with its message. `repo` defaults to the files' repository."""
    env = {**os.environ, "TZ": "UTC"}
    files = [str(f) for f in change.files]
    if repo is None:
        repo = Path(subprocess.run(["git", "-C", str(change.files[0].parent), "rev-parse", "--show-toplevel"],
                                   capture_output=True, text=True, check=True, timeout=30).stdout.strip())
    for args in (["add", "--", *files], ["commit", "-m", change.message, "--", *files]):
        subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True, timeout=30)
