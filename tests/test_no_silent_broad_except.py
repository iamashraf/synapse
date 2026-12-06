"""No broad exception handler swallows a failure unseen, and none swallows a task cancellation.

A handler that catches Exception, BaseException or everything must re-raise, log through the module's `log` (or
errlog.warn_limited), hand the exception on, write an audit row or start a fault handoff. Otherwise its `except` line carries `# noqa: BLE001` plus the reason it is safe.
A handler that catches BaseException or CancelledError must re-raise unconditionally. contextlib.suppress(Exception)
and a discarded asyncio.gather(return_exceptions=True) or create_task(...) are the same defect in another form."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BROAD = {"Exception", "BaseException", None}
CANCEL = {"BaseException", "CancelledError", None}
LEVELS = {"exception", "error", "warning", "info", "debug", "critical"}
OBSERVERS = re.compile(r"audit|fault_handoff|warn_limited")
MARKER = re.compile(r"#\s*noqa:\s*BLE001\b\W*(\w.{8,})")  # the reason: a few words, not a bare code


def _caught(h: ast.ExceptHandler) -> set:
    if h.type is None:
        return {None}
    elts = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
    return {e.attr if isinstance(e, ast.Attribute) else getattr(e, "id", "?") for e in elts}


def _name(f: ast.expr) -> str:
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def _observed(h: ast.ExceptHandler) -> bool:
    if any(isinstance(s, ast.Raise) for s in h.body):
        return True
    for n in ast.walk(ast.Module(body=h.body, type_ignores=[])):
        if h.name and isinstance(n, ast.Name) and n.id == h.name:
            return True  # the exception (or its class) is handed on: a result, a degrade hook, a printed type
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Attribute) and f.attr in LEVELS and isinstance(f.value, ast.Name) and f.value.id == "log":
                return True
            if OBSERVERS.search(_name(f)):
                return True
    return False


def _findings(path: Path, rel: str) -> list[str]:
    src = path.read_text()
    lines = src.splitlines()
    out = []

    def marked(lineno: int) -> bool:
        return bool(MARKER.search(lines[lineno - 1]))

    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.ExceptHandler):
            caught = _caught(n)
            if caught & CANCEL and not any(isinstance(s, ast.Raise) and s.exc is None for s in n.body):
                out.append(f"{rel}:{n.lineno} catches a cancellation without re-raising it")
            elif caught & BROAD and not _observed(n) and not marked(n.lineno):
                out.append(f"{rel}:{n.lineno} silent broad except")
        elif isinstance(n, ast.Call) and _name(n.func) == "suppress" and {_name(a) for a in n.args} & {"Exception", "BaseException"}:
            out.append(f"{rel}:{n.lineno} suppress(Exception)")
        elif isinstance(n, ast.Expr):
            c = n.value.value if isinstance(n.value, ast.Await) else n.value
            if not isinstance(c, ast.Call) or marked(n.lineno):
                continue
            if _name(c.func) == "gather" and any(k.arg == "return_exceptions" for k in c.keywords):
                out.append(f"{rel}:{n.lineno} gather(return_exceptions=True) result discarded")
            elif _name(c.func) in ("create_task", "ensure_future"):
                out.append(f"{rel}:{n.lineno} task dropped: no reference, no done-callback")
    return out


def _scan(*dirs: str) -> list[str]:
    return [f for d in dirs for p in sorted((ROOT / d).rglob("*.py")) for f in _findings(p, str(p.relative_to(ROOT)))]


def test_no_silent_broad_handler_in_synapse_or_scripts():
    assert _scan("synapse", "scripts") == []


def test_the_scan_sees_each_defect(tmp_path):
    f = tmp_path / "x.py"
    f.write_text(
        "import asyncio, contextlib\n"
        "try: a()\nexcept Exception: pass\n"                                      # 3 silent
        "try: a()\nexcept Exception: log.warning('x')\n"                            # 5 ok
        "try: a()\nexcept Exception:  # noqa: BLE001 the close must not hide the result\n    pass\n"  # 7 ok
        "try: a()\nexcept Exception:  # noqa: BLE001\n    pass\n"                   # 10 marker without reason
        "try: a()\nexcept BaseException:\n    cleanup()\n    raise\n"               # 13 ok
        "try: a()\nexcept asyncio.CancelledError:\n    if x: raise\n"               # 17 swallowed cancel
        "try: a()\nexcept ValueError: pass\n"                                       # 20 narrow: ok
        "with contextlib.suppress(Exception): a()\n"                                # 21
        "async def g():\n    await asyncio.gather(t, return_exceptions=True)\n"     # 23
        "    asyncio.create_task(g())\n"                                            # 24
        "    r = await asyncio.gather(t, return_exceptions=True)\n"                 # 25 ok: read
        "try: a()\nexcept Exception as e: raise RuntimeError('x') from e\n"         # 27 ok
        "try: a()\nexcept Exception: start_fault_handoff(d, s)\n")                  # 29 ok
    assert sorted(int(x.split(" ", 1)[0].split(":")[1]) for x in _findings(f, "x.py")) == [3, 10, 17, 21, 23, 24]
