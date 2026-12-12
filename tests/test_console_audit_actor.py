"""One actor key for every console audit write: the staff id, never the numeric user id."""
import ast
from pathlib import Path

CONSOLE = Path(__file__).resolve().parents[1] / "synapse" / "console"


def _actor_args(tree):
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
        if name in ("audit", "audit_off") and len(n.args) > 1:
            yield n, n.args[1]  # (ctx, actor, ...)
        elif name == "write" and isinstance(f, ast.Attribute) and ast.unparse(f.value).endswith("audit") and n.args:
            yield n, n.args[0]
        elif name == "to_thread" and n.args and ast.unparse(n.args[0]).endswith("audit.write") and len(n.args) > 1:
            yield n, n.args[1]


def test_no_console_audit_write_names_the_actor_by_numeric_user_id():
    bad = [f"{p.name}:{n.lineno} {ast.unparse(a)}" for p in sorted(CONSOLE.glob("*.py"))
           for n, a in _actor_args(ast.parse(p.read_text())) if ast.unparse(a).endswith(".id") or ast.unparse(a) in ("uid", "str(uid)")]
    assert not bad, bad

