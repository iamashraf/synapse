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


# Literal credential names outside a secret_from_env call: the reads above miss `name = "X"; os.environ[name]`, so any such
# literal fails unless it is listed here with its reason. shortcut: a name built at run time ("LIVEKIT_" + "API_SECRET") still
# passes; upgrade to a runtime guard (an os.environ wrapper) if that pattern ever appears.
LITERAL_ALLOWED = {
    ("synapse/providers/registry.py", "ANTHROPIC_API_KEY"),  # named only to refuse it in the environment
    ("synapse/providers/registry.py", "ANTHROPIC_AUTH_TOKEN"),
    ("synapse/setup/registry.py", "LANGFUSE_NEXTAUTH_SECRET"),  # host-side names of regenerable values, never read
    ("synapse/setup/registry.py", "LANGFUSE_REDIS_AUTH"),
    ("synapse/setup/registry.py", "LANGFUSE_VIEWER_PASSWORD"),
    ("synapse/sim/runner.py", "LIVEKIT_API_SECRET"),  # the offline simulator's fake value (setdefault)
}


def literals(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    through_reader = {id(n.args[0]) for n in ast.walk(tree) if isinstance(n, ast.Call) and n.args
                      and getattr(n.func, "id", getattr(n.func, "attr", None)) == "secret_from_env"}
    rel = str(path.relative_to(ROOT))
    return [f"{rel}:{n.lineno} {n.value}" for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and credential(n.value) and id(n) not in through_reader and (rel, n.value) not in LITERAL_ALLOWED]


def test_no_credential_name_literal_outside_the_reader():
    assert [o for p in sorted((ROOT / "synapse").rglob("*.py")) if p != READER for o in literals(p)] == []


def test_the_literal_guard_catches_indirection(tmp_path):
    p = tmp_path / "x.py"
    p.write_text('import os\nname = "LIVEKIT_API_SECRET"\na = os.environ[name]\nb = dict(os.environ)["LANGFUSE_SECRET_KEY"]\n'
                 'c = secret_from_env("TEST_RESET_TOKEN")\n')
    global ROOT
    old, ROOT = ROOT, tmp_path
    try:
        assert sorted(o.split(" ", 1)[1] for o in literals(p)) == ["LANGFUSE_SECRET_KEY", "LIVEKIT_API_SECRET"]
        assert [o.split(" ", 1)[1] for o in offenders(p)] == ["LANGFUSE_SECRET_KEY"]  # the dict(os.environ)[...] read itself
    finally:
        ROOT = old


def _calls_in(path: Path, fn: str) -> list[tuple[str, str]]:
    """(enclosing function, first argument) for each call of fn in path."""
    out = []
    for f in ast.walk(ast.parse(path.read_text())):
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for n in ast.walk(f):
                if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", None)) == fn:
                    out.append((f.name, _const(n.args[0]) if n.args else ""))
    return out


def test_the_livekit_secret_is_read_only_at_start_never_in_a_job_process():
    # The LiveKit SDK copies the pair into the worker's own environment (LIVEKIT_API_SECRET beside LIVEKIT_API_SECRET_FILE),
    # and job processes inherit it. Under SYNAPSE_REQUIRE_SECRET_FILES=1 a check there would refuse, so the reads and the
    # start-up check stay in the main process: main()/use_livekit_credentials in the worker, create_app in call-state.
    worker = [c for p in (ROOT / "synapse/workers").rglob("*.py") for c in _calls_in(p, "secret_from_env") + _calls_in(p, "check_secret_env")]
    assert sorted(worker, key=str) == [("use_livekit_credentials", "LIVEKIT_API_SECRET"), ("use_livekit_credentials", None)]
    reads = [(str(p.relative_to(ROOT)), c) for p in (ROOT / "synapse").rglob("*.py") if p != READER
             for c in _calls_in(p, "secret_from_env") if c[1] == "LIVEKIT_API_SECRET"]
    assert sorted(reads) == [("synapse/callstate/app.py", ("create_app", "LIVEKIT_API_SECRET")),
                             ("synapse/workers/agent.py", ("use_livekit_credentials", "LIVEKIT_API_SECRET"))]
