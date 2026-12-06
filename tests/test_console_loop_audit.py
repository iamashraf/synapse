"""No async console code writes an audit row on the event loop: the write fsyncs under a lock that worker threads hold too,
so a direct call stalls every stream and request. Async code goes through auth.audit_off or asyncio.to_thread."""
import ast
from pathlib import Path

CONSOLE = Path(__file__).resolve().parents[1] / "synapse" / "console"


def own_calls(fn):
    """The calls in fn's own body, not in the functions or lambdas it defines."""
    todo = list(fn.body)
    while todo:
        n = todo.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(n, ast.Call):
            yield n
        todo.extend(ast.iter_child_nodes(n))


def name_of(call):
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)


def writes(call):
    return name_of(call) == "audit" or ast.unparse(call.func).endswith("audit.write")


def test_no_async_console_code_writes_an_audit_row_on_the_loop():
    found = []
    for path in sorted(CONSOLE.glob("*.py")):
        tree = ast.parse(path.read_text())
        defs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
        writers = {d.name for d in defs if any(writes(c) for c in own_calls(d))}
        for fn in (n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)):
            found += [f"{path.name}:{c.lineno} {fn.name} -> {name_of(c)}" for c in own_calls(fn)
                      if writes(c) or name_of(c) in writers]
    assert found == []
