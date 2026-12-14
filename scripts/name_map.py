"""Old-to-new map of logger channels, tracer and meter scopes and service names.

`--write` regenerates docs/ref-name-map.md. `--check` exits 1 when the doc is out of date.
The folder move passes its module mapping to `render` to fill the `new` column.
A logger name counts when it is a literal, a module constant or the loop variable over a literal tuple.
"""
import ast
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "ref-name-map.md"
KINDS = ("logger", "tracer scope", "meter scope", "langfuse service", "otel service")
_COMPOSE = ("deploy/compose.otel.yaml", "deploy/compose.mcp-apps.yaml")
_MAX_FILES = 6
_METERED = ("count", "observe")
_SERVICE = re.compile(r"OTEL_SERVICE_NAME\s*[:=]\s*[\"']?([\w.-]+)")
_INTRO = """# Name map

The folder move renames loggers, scopes and service names by this table. The `new` column equals `old` until the move fills it.
`scripts/name_map.py --write` regenerates the tables. `tests/test_name_map.py` fails when a name in the code is missing here.

Loggers named `__name__` follow their module and are not listed. Third-party loggers set by a literal loop (`httpx`, `mem0`, `livekit.agents`) are listed.
"""
_TITLES = {
    "logger": "Loggers",
    "tracer scope": "Tracer scopes",
    "meter scope": "Meter scopes",
    "langfuse service": "Langfuse services",
    "otel service": "OTel services",
}


def _strs(node: ast.AST | None) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List)) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
        return [e.value for e in node.elts]
    return []


def _names(call: ast.Call, tree: ast.AST) -> list[str]:
    """The literal first argument, or what a variable argument holds: a module constant or a loop over literals."""
    arg = call.args[0] if call.args else None
    if not isinstance(arg, ast.Name):
        return _strs(arg)
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == arg.id:
            out += _strs(node.iter)
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == arg.id for t in node.targets):
            out += _strs(node.value) if isinstance(node.value, ast.Constant) else []
    return out


def _otel_aliases(tree: ast.AST) -> tuple[set[str], dict[str, str]]:
    """Local names bound to the synapse.otel module, and local names bound to its count or observe."""
    mods: set[str] = set()
    funcs: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.asname for a in node.names if a.name == "synapse.otel" and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "synapse":
            mods |= {a.asname or a.name for a in node.names if a.name == "otel"}
        elif isinstance(node, ast.ImportFrom) and node.module == "synapse.otel":
            funcs |= {a.asname or a.name: a.name for a in node.names if a.name in _METERED}
    return mods, funcs


def _sites(root: Path) -> dict[str, dict[str, set[str]]]:
    """Kind to name to the files that hold it."""
    found: dict[str, dict[str, set[str]]] = {k: {} for k in KINDS}

    def add(kind: str, name: str, path: Path) -> None:
        found[kind].setdefault(name, set()).add(path.relative_to(root).as_posix())

    callee = {"getLogger": "logger", "bridge_logger": "logger", "get_tracer": "tracer scope", "get_meter": "meter scope", "make_provider": "langfuse service",
              "collector_provider": "langfuse service"}
    for path in sorted((root / "synapse").rglob("*.py")):
        tree = ast.parse(path.read_text(), str(path))
        module = ".".join(path.relative_to(root).with_suffix("").parts).removesuffix(".__init__")
        mods, funcs = _otel_aliases(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            attr = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if attr in callee:
                names = _names(node, tree)
                if attr == "bridge_logger" and not names:
                    raise ValueError(f"{path}:{node.lineno}: bridge_logger name is not a literal or constant; the map cannot list it")
                for name in names:
                    add(callee[attr], name, path)
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in mods and func.attr in _METERED:
                add("meter scope", module, path)
            elif isinstance(func, ast.Name) and funcs.get(func.id) in _METERED:
                add("meter scope", module, path)
    for rel in _COMPOSE:
        for name in _SERVICE.findall((root / rel).read_text()):
            add("otel service", name, root / rel)
    return found


def collect(root: Path) -> dict[str, set[str]]:
    return {kind: set(names) for kind, names in _sites(root).items()}


def _new(old: str, mapping: dict[str, str]) -> str:
    parts = old.split(".")
    for i in range(len(parts), 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in mapping:
            return ".".join([mapping[prefix], *parts[i:]])
    return old


def _where(files: set[str]) -> str:
    if len(files) <= _MAX_FILES:
        return ", ".join(sorted(files))
    return f"{len(files)} files in {os.path.commonpath([os.path.dirname(f) for f in files])}"


def render(names: dict[str, set[str]], mapping: dict[str, str] | None = None) -> str:
    sites = _sites(ROOT)
    out = [_INTRO]
    for kind in KINDS:
        out += [f"## {_TITLES[kind]}\n", "| kind | old | new | where |", "|---|---|---|---|"]
        for old in sorted(names.get(kind, ())):
            where = _where(sites[kind].get(old, set()))
            out.append(f"| {kind} | `{old}` | `{_new(old, mapping or {})}` | {where} |")
        out.append("")
    out += ["## Langfuse saved views\n", "| kind | old | new | where |", "|---|---|---|---|", ""]
    return "\n".join(out)


def load(path: Path) -> dict[str, dict[str, str]]:
    rows: dict[str, dict[str, str]] = {}
    for line in path.read_text().splitlines():
        cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 4 and cells[0] != "kind" and not set(cells[0]) <= {"-"}:
            rows.setdefault(cells[0], {})[cells[1]] = cells[2]
    return rows


def main(argv: list[str]) -> int:
    text = render(collect(ROOT))
    if "--write" in argv:
        DOC.write_text(text)
    elif "--check" in argv:
        if not DOC.exists() or DOC.read_text() != text:
            print("docs/ref-name-map.md is out of date: run python scripts/name_map.py --write")
            return 1
    else:
        print("usage: name_map.py --write | --check")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
