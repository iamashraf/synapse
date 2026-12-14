"""The folders a source-scan test reads, named once. A scan that finds fewer files than its floor fails, so a moved or
renamed folder breaks the test instead of leaving it with nothing to check (`glob` and `rglob` return empty on a missing folder).
After a folder move, change the path here and nowhere else."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _root(rel: str) -> Path:
    path = ROOT / rel
    assert path.is_dir(), f"scan root {rel} is missing: a test scans it, so it moved or was renamed"
    return path


SYNAPSE = _root("synapse")
SCRIPTS = _root("scripts")
DEPLOY = _root("deploy")
CONSOLE = _root("synapse/console")
CUSTOMER = _root("synapse/customer")
FLOWS = _root("flows")
VOICEPRINT = _root("synapse/voiceprint")
KNOWLEDGE = _root("synapse/knowledge")
WORKERS = _root("synapse/workers")
SAMPLE_BANK_DOCS = _root("seed/sample-bank/knowledge/docs")


def scan(root: Path, pattern: str, floor: int, recursive: bool = True) -> list[Path]:
    """Sorted files under root matching pattern. Fails when fewer than `floor` match: set it just under today's count."""
    assert root.is_dir(), f"scan root {root} is missing"
    found = sorted(root.rglob(pattern) if recursive else root.glob(pattern))
    assert len(found) >= floor, f"{root}/{pattern}: {len(found)} files, expected at least {floor}"
    return found


FLOORS = {"synapse": 400, "scripts": 15, "deploy": 1}  # python files, just under today's count


def python_files(*dirs: str) -> list[Path]:
    """Every .py under the named top-level folders, each held to its floor."""
    return [p for d in dirs for p in scan(ROOT / d, "*.py", FLOORS[d])]


PACKAGE_FLOORS = {"voiceprint": 4, "customer": 4, "knowledge": 20}  # top-level .py files, just under today's count


def package_files(root: Path) -> list[Path]:
    """The top-level .py files of a named package folder, held to its floor."""
    assert root.name in PACKAGE_FLOORS, f"{root.name}: no floor named for this package in PACKAGE_FLOORS"
    return scan(root, "*.py", PACKAGE_FLOORS[root.name], recursive=False)


WEB_FLOORS = {"synapse/console/web/src": 30, "synapse/console/web/customer/src": 30}  # ts, tsx, js, jsx files


def web_files(rel: str) -> list[Path]:
    """Every ts/tsx/js/jsx file under a named web source folder, held to its floor."""
    root = ROOT / rel
    assert root.is_dir(), f"scan root {rel} is missing: a test scans it, so it moved or was renamed"
    found = sorted(p for ext in ("*.ts", "*.tsx", "*.js", "*.jsx") for p in root.rglob(ext))
    assert len(found) >= WEB_FLOORS[rel], f"{rel}: {len(found)} web files, expected at least {WEB_FLOORS[rel]}"
    return found
