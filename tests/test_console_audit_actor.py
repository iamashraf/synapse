"""One actor key for every console audit write: the staff id, never the numeric user id."""
import ast
from pathlib import Path

from test_console_reviews import env  # noqa: F401  (fixture)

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


def test_a_row_stored_with_the_old_numeric_user_id_is_still_named_and_found_by_staff_id(tmp_path):
    """Stored rows are never rewritten: readers keep accepting the user-id actor (bound: rows written before this change)."""
    import time
    from console_fixtures import Env
    from synapse.console.audit import JsonlAudit
    from synapse.console.tools_api import ToolsConfig
    from test_console_audit_api import client
    f = tmp_path / "audit.jsonl"
    e = Env(tmp_path, tools=ToolsConfig(audit_files=(f,)), audit=JsonlAudit(f, time.time))
    sid = e.app.state.ctx.users.get_any(e.admin.id).staff_id
    e.app.state.ctx.audit.write(e.admin.id, "tools.canary_set", "tool:old", "success", reason="ok")
    e.app.state.ctx.audit.write(sid, "tools.canary_set", "tool:new", "success", reason="ok")
    su = client(e, "superuser")
    rows = {i["resource"]: i for i in su.get("/api/audit?action=tools.canary_set").json()["items"]}
    assert rows["tool:old"]["actor"] == str(e.admin.id) and rows["tool:old"]["actor_name"] == "alice"
    assert rows["tool:new"]["actor"] == sid and rows["tool:new"]["actor_name"] == "alice"
    assert su.get(f"/api/audit?action=tools.canary_set&actor={sid}").json()["total"] == 2


def test_a_tool_is_created_by_the_staff_id_and_an_old_user_id_author_is_migrated_once(tmp_path):
    """tools.created_by is a plain data column: new rows hold the staff id; init converts a stored user id once, never a row twice."""
    import sqlite3
    from synapse.console import store
    from console_fixtures import Env
    from test_console_tools import CRM, ToolsConfig, load_connectors, mk
    import json
    f = tmp_path / "connectors.json"
    f.write_text(json.dumps({"connectors": [CRM]}))
    e = Env(tmp_path, tools=ToolsConfig(load_connectors(f)))
    assert mk(e.admin).status_code == 201
    db = e.app.state.ctx.users.path
    q = "SELECT name, created_by, typeof(created_by) FROM tools ORDER BY name"
    assert sqlite3.connect(db).execute(q).fetchall() == [("lookup_crm", e.admin.staff_id, "text")]
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO tools(name,title,connector,state,created_by,created_at) VALUES('old_one','t','crm','draft',?,0)", (e.admin.id,))
    store.init(tmp_path / "console")
    store.init(tmp_path / "console")
    assert sqlite3.connect(db).execute(q).fetchall() == [("lookup_crm", e.admin.staff_id, "text"), ("old_one", e.admin.staff_id, "text")]


def test_a_review_is_stored_by_staff_id_and_a_score_stored_with_a_name_still_reads(env):
    import sqlite3
    from test_console_reviews import CALL, put, scores
    e = env
    assert put(e.sup, body={"expected_version": 0, "scores": scores()}).status_code == 200
    db = e.app.state.ctx.users.path
    assert sqlite3.connect(db).execute("SELECT scored_by FROM review_scores WHERE call_id=?", (CALL,)).fetchone() == (e.sup.staff_id,)
    assert e.sup.get(f"/api/reviews/{CALL}").json()["scored_by"] == "sam"
    with sqlite3.connect(db) as c:   # a row written before the staff id: the name as stored
        c.execute("UPDATE review_scores SET scored_by='olga' WHERE call_id=?", (CALL,))
    assert e.sup.get(f"/api/reviews/{CALL}").json()["scored_by"] == "olga"
    assert e.sup.get("/api/reviews?state=reviewed").json()["reviews"][0]["reviewed_by"] == "olga"
