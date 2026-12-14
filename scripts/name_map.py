"""Old-to-new map of logger channels, tracer and meter scopes and service names.

`--write` regenerates docs/ref-name-map.md. `--check` exits 1 when the doc is out of date.
The folder move passes its module mapping to `render` to fill the `new` column.
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "ref-name-map.md"
KINDS = ("logger", "tracer scope", "meter scope", "langfuse service", "otel service")
_COMPOSE = ("deploy/compose.otel.yaml", "deploy/compose.mcp-apps.yaml")
_SERVICE = re.compile(r"OTEL_SERVICE_NAME:\s*([\w.-]+)")
_INTRO = """# Name map

The folder move renames loggers, scopes and service names by this table. The `new` column equals `old` until the move fills it.
`scripts/name_map.py --write` regenerates the tables. `tests/test_name_map.py` fails when a name in the code is missing here.

Loggers named `__name__` follow their module and are not listed.
"""
_TITLES = {
    "logger": "Loggers",
    "tracer scope": "Tracer scopes",
    "meter scope": "Meter scopes",
    "langfuse service": "Langfuse services",
    "otel service": "OTel services",
}


def _literal(call: ast.Call) -> str | None:
    arg = call.args[0] if call.args else None
    return arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None


def _sites(root: Path) -> dict[str, dict[str, set[str]]]:
    """Kind to name to the files that hold it."""
    found: dict[str, dict[str, set[str]]] = {k: {} for k in KINDS}

    def add(kind: str, name: str, path: Path) -> None:
        found[kind].setdefault(name, set()).add(path.relative_to(root).as_posix())

    callee = {"getLogger": "logger", "get_tracer": "tracer scope", "get_meter": "meter scope", "make_provider": "langfuse service"}
    for path in sorted((root / "synapse").rglob("*.py")):
        tree = ast.parse(path.read_text(), str(path))
        module = ".".join(path.relative_to(root).with_suffix("").parts).removesuffix(".__init__")
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            attr = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if attr in callee and (name := _literal(node)):
                add(callee[attr], name, path)
            elif attr in ("count", "observe") and isinstance(func, ast.Attribute) and getattr(func.value, "id", "") == "otel":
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


def render(names: dict[str, set[str]], mapping: dict[str, str] | None = None, sites: dict[str, dict[str, set[str]]] | None = None) -> str:
    out = [_INTRO]
    for kind in KINDS:
        out += [f"## {_TITLES[kind]}\n", "| kind | old | new | where |", "|---|---|---|---|"]
        for old in sorted(names.get(kind, ())):
            where = ", ".join(sorted((sites or {}).get(kind, {}).get(old, ())))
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
    sites = _sites(ROOT)
    text = render({k: set(v) for k, v in sites.items()}, sites=sites)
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
