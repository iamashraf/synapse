"""Every global a tool module's code reads is defined in that module or a builtin. An undefined name sits on an error
path (front_door's forget_me logged with a `log` it never defined) and only fires when the bank or memory fails."""
import ast
import builtins
import symtable
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent / "synapse"
MODULES = sorted([*ROOT.glob("workers/*.py"), *ROOT.glob("tools/*.py"), ROOT / "console/tools_api.py", ROOT / "control/observers.py"])


def _globals_read(t: symtable.SymbolTable):
    for s in t.get_symbols():
        if s.is_referenced() and (s.is_global() and not s.is_declared_global()) and not s.is_assigned():
            yield s.get_name()
    for c in t.get_children():
        yield from _globals_read(c)


def _defined(tree: ast.Module) -> set[str]:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            out |= {(a.asname or a.name).split(".")[0] for a in n.names}
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            out.add(n.id)
        elif isinstance(n, ast.Global):
            out |= set(n.names)
    return out


def test_the_scan_finds_the_tool_modules():
    assert len(MODULES) >= 40, "the module-level listing found too few tool modules: a folder moved"


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_undefined_global(path):
    src = path.read_text()
    tree = ast.parse(src)
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names) for n in ast.walk(tree)):
        pytest.skip("star import")
    known = _defined(tree) | set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__package__", "__conditional_annotations__"}
    missing = sorted(set(_globals_read(symtable.symtable(src, str(path), "exec"))) - known)
    assert not missing, f"{path.name}: undefined {missing}"
