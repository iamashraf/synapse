"""Whether git tracks a file. Lives outside synapse/evals, which may not import subprocess."""
import subprocess
from pathlib import Path


def tracked(file: Path) -> bool:
    """Whether git has `file` in the index or in HEAD (so `git rm`/`git mv` of a committed file still counts). No .git above the
    file: False. With one, only `ls-files --error-unmatch` exit 1 (and no HEAD history) means untracked; git missing (OSError) or
    any other failure raises, so a broken git cannot switch the check off."""
    if not any((d / ".git").exists() for d in (file.resolve().parent, *file.resolve().parent.parents)):
        return False

    def git(*args):
        return subprocess.run(["git", *args], cwd=file.parent, capture_output=True, text=True, timeout=30)  # a hang raises TimeoutExpired: fail closed
    r = git("ls-files", "--error-unmatch", "--", file.name)
    if r.returncode == 0:
        return True
    if r.returncode != 1:
        raise RuntimeError(f"cannot tell whether git tracks {file} (git ls-files exit {r.returncode}): {r.stderr.strip()}")
    r = git("rev-parse", "-q", "--verify", "HEAD")
    if r.returncode == 1:
        return False
    if r.returncode != 0:
        raise RuntimeError(f"cannot read git HEAD for {file} (exit {r.returncode}): {r.stderr.strip()}")
    r = git("log", "-1", "--format=%H", "--", file.name)
    if r.returncode != 0:
        raise RuntimeError(f"cannot read git history of {file} (exit {r.returncode}): {r.stderr.strip()}")
    return bool(r.stdout.strip())
