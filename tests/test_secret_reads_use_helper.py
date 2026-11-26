"""Every credential a service reads from its environment goes through synapse.providers.secrets (decision 0110):
an AST scan of synapse/ for env reads (os.environ, os.getenv, env.get, env[...]) of a credential-looking name, and for
open() of a /run/secrets path, outside the reader module."""
import ast
import re
from pathlib import Path

from synapse.providers.secrets import ALLOWED_NAMES, SECRET_NAME

ROOT = Path(__file__).resolve().parents[1]
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]+")
READER = ROOT / "synapse/providers/secrets.py"
# the offline simulator fills fake LiveKit values with setdefault (synapse/sim/runner.py); it reads nothing
SIMULATOR = ROOT / "synapse/sim/runner.py"


def credential(name: str) -> bool:
    return bool(ENV_NAME.fullmatch(name) and SECRET_NAME.search(name)) and not name.endswith("_FILE") and name not in ALLOWED_NAMES


def _const(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def offenders(path: Path) -> list[str]:
    out = []
    for n in ast.walk(ast.parse(path.read_text())):
        name = None
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.args:
            if n.func.attr in ("get", "getenv", "pop") or (n.func.attr == "setdefault" and path != SIMULATOR):
                name = _const(n.args[0])
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "open" and n.args:
            if (p := _const(n.args[0])) and p.startswith("/run/secrets"):
                out.append(f"{path.relative_to(ROOT)}:{n.lineno} open({p})")
        elif isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load):
            name = _const(n.slice)
        if name and credential(name):
            out.append(f"{path.relative_to(ROOT)}:{n.lineno} {name}")
    return sorted(out, key=lambda o: int(o.split(":")[1].split(" ")[0]))


def test_no_credential_is_read_around_the_reader():
    bad = [o for p in sorted((ROOT / "synapse").rglob("*.py")) if p != READER for o in offenders(p)]
    assert bad == []


def test_the_scan_catches_the_old_reads(tmp_path):
    p = tmp_path / "x.py"
    p.write_text('import os\na = os.environ.get("LIVEKIT_API_SECRET")\nb = env["LANGFUSE_SECRET_KEY"]\n'
                 'c = os.getenv("TEST_RESET_TOKEN")\nd = open("/run/secrets/x")\nok = env.get("STAFF_TOKEN_FILE"), env.get("LIVEKIT_API_KEY")\n')
    global ROOT
    old, ROOT = ROOT, tmp_path
    try:
        assert [o.split(" ", 1)[1] for o in offenders(p)] == ["LIVEKIT_API_SECRET", "LANGFUSE_SECRET_KEY", "TEST_RESET_TOKEN",
                                                              "open(/run/secrets/x)"]
    finally:
        ROOT = old
