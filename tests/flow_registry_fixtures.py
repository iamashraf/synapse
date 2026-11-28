"""Temp flow and prompt roots, a fixed clock, and shortcuts to add and publish the example flow."""
import io
import shutil
import subprocess
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from flow_fixtures import EXAMPLE
from registry_fixture import build_fixture_registry
from synapse.flow import lines, store

ACTOR, CHANNEL = "tester", "shell"
EXAMPLE_V2 = EXAMPLE.replace("Front door, then the lost-card team.", "Front door, then the lost-card team (v2).")


def clock() -> datetime:
    return datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def committed_flows(tmp: Path) -> Path:
    """flows/ as committed at HEAD, never the working copy: the owner's checkout holds uncommitted flow state."""
    tar = subprocess.run(["git", "archive", "HEAD", "flows"], cwd=store.FLOWS_ROOT.parent, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(tmp, filter="data")
    return tmp / "flows"


_head: Path | None = None


def head_flows() -> Path:
    """One read-only snapshot of HEAD's flows/ per test process, for tests that only read the committed flow data."""
    global _head
    if _head is None:
        _head = committed_flows(Path(tempfile.mkdtemp(prefix="flows_head_")))
    return _head


def roots(tmp_path: Path) -> tuple[Path, Path]:
    """(flows root, prompts root); the prompts are the test-owned fixture registry."""
    return tmp_path / "flows", build_fixture_registry(tmp_path / "prompts")


def add(root: Path, prompts: Path, text: str = EXAMPLE, **kw):
    return store.add_candidate("lost_card_line", text, fmt="yaml", actor=ACTOR, channel=CHANNEL, now=clock, root=root,
                               prompts_root=prompts, **kw)


def publish(root: Path, prompts: Path, version: str, approval: str | None = None):
    return store.publish("lost_card_line", version, actor=ACTOR, channel=CHANNEL, approval=approval, reason="ready",
                         now=clock, root=root, prompts_root=prompts)


def two_published(root: Path, prompts: Path) -> None:
    add(root, prompts)
    publish(root, prompts, "v001")
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")


def v002_flows(tmp: Path) -> Path:
    """A temp copy of the committed flows/ with `main` bound to lost_card_line v002 (the committed `main` is main_line v001)."""
    root = tmp / "flows"
    if not root.exists():
        shutil.copytree(store.FLOWS_ROOT, root)
        lines.bind("main", "lost_card_line", "v002", number=None, label="Main line", exposure="public", approval=None,
                   actor=ACTOR, channel=CHANNEL, root=root)
    return root
