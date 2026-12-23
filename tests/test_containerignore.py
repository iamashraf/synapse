"""Every path a Dockerfile COPYs from the build context must be let through by .containerignore (an allowlist: '*' then '!path')."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWED = [ln[1:].strip("/") for ln in (ROOT / ".containerignore").read_text().splitlines() if ln.startswith("!")]
IGNORED = [ln.strip("/") for ln in (ROOT / ".containerignore").read_text().splitlines()
           if ln and not ln.startswith(("!", "#", "*", "**"))]


def _sources(dockerfile: Path):
    for ln in dockerfile.read_text().splitlines():
        m = re.match(r"\s*COPY\s+(.*)", ln)
        if not m or "--from" in m.group(1):
            continue
        parts = [p for p in m.group(1).split() if not p.startswith("--")]
        yield from parts[:-1]


def _let_through(src: str) -> bool:
    src = src.strip("/")
    return any(src == a or src.startswith(a + "/") for a in ALLOWED)


def test_every_dockerfile_copy_source_is_allowed_by_containerignore():
    missing, checked = [], 0
    dockerfiles = sorted((ROOT / "deploy").glob("*.Dockerfile"))
    assert dockerfiles, "no deploy/*.Dockerfile found: nothing to check"
    for df in dockerfiles:
        for src in _sources(df):
            if src.startswith(("$", "http")) or "*" in src or not (ROOT / src).exists():
                continue   # not in this context (livekit.Dockerfile builds from its own source tree)
            checked += 1
            if not _let_through(src):
                missing.append(f"{df.name}: {src}")
    assert checked, "no COPY source was in the build context: nothing was checked"
    assert not missing, f"COPY sources the build context drops: {missing}"
