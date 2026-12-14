import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from synapse.policy.service import check_routes
from synapse.studio import policy_rows
from synapse.studio import routes as R
from synapse.studio.activeset import builtin_activeset
from synapse.studio.api import assistant as A
from synapse.studio.api import staff
from synapse.studio.assistant.staging import Staging
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.worker import LocalPort
from synapse.studio.audit import StudioAudit
from synapse.studio.ops import Studio
from synapse.studio.routes import Reply, Route
from synapse.studio.store import KINDS, Store
from test_studio_api_foundation import Chain, Peer

WALL = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
NOW = WALL.timestamp()
BASE = R.BASE + "/assistant"
ALICE, BOB = f"adm-0101;admin;{NOW}", f"adm-0103;admin;{NOW}"


class Turns:
    def __init__(self):
        self.jobs, self.live = [], set()

    def enqueue(self, session, message_id):
        self.jobs.append((session, message_id))
        return f"j{len(self.jobs)}"

    def running(self, session):
        return session in self.live


class Clock:
    def __init__(self):
        self.t = WALL

    def __call__(self):
        return self.t


class Env:
    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setattr(staff, "TEST_ENABLED", True)
        self.clock, self.chain, self.turns = Clock(), Chain(), Turns()
        self.assistant_roles = {"adm-0101": "admin", "adm-0103": "admin"}
        self.store = Store(tmp_path / "s.db", clock=self.clock)
        self.assistant = AssistantStore(self.store, clock=self.clock)
        self.studio = Studio(self.store, StudioAudit(self.chain), {k: (lambda b, a: []) for k in KINDS},
                             builtin_activeset, clock=lambda: NOW)
        self.staging = Staging(self.studio, self.assistant, self.chain, roles=lambda u: "admin")
        self.svc = svc = A.AssistantServices(self.assistant, self.staging, LocalPort(self.studio, self.assistant, self.chain, self.staging, roles=self.assistant_roles.get),
                                  self.turns, self.assistant_roles.get)
        decider = R.studio_decider(self.chain, wall=lambda: WALL)
        app = R.build_app(self.studio, staff.TestStaff(), decider=decider, routes=R.ROUTES,
                          handlers=R.HANDLERS, ports={80: "internal"}, assistant=svc)
        self.http = TestClient(Peer(app), raise_server_exceptions=False)

    def call(self, method, path, who=ALICE, peer="staff-gateway", **kw):
        h = {"x-peer": peer, **({"x-test-staff": who} if who else {})}
        return self.http.request(method, BASE + path if path.startswith("/") else path, headers=h, **kw)

    def session(self, who=ALICE):
        return self.call("POST", "/sessions", who).json()["id"]

    def close(self):
        self.store.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    yield e
    e.close()


def test_session_routes_owner_only_404_for_others(env):
    r = env.call("POST", "/sessions")
    assert r.status_code == 201
    sid = r.json()["id"]
    got = env.call("GET", f"/sessions/{sid}").json()
    assert got["status"] == "open" and got["limits"]["session_turns"] == 40 and got["tokens"] == 0
    for method in ("GET", "DELETE"):
        assert env.call(method, f"/sessions/{sid}", BOB).status_code == 404
    assert env.call("GET", f"/sessions/{sid}/messages", BOB).status_code == 404
    assert env.call("DELETE", f"/sessions/{sid}").json()["status"] == "closed"
    assert env.call("GET", "/sessions/nope").status_code == 404


def test_message_blocked_by_secret_scan_400_nothing_stored(env):
    env.assistant.beat()
    sid = env.session()
    r = env.call("POST", f"/sessions/{sid}/messages", json={"text": "my card is 4111 1111 1111 1111", "attachments": []})
    assert r.status_code == 400 and r.json()["error"]["code"] == "secret_in_message" and "4111" not in r.text
    assert env.assistant.messages(sid).items == () and env.turns.jobs == []
    big = env.call("POST", f"/sessions/{sid}/messages", json={"text": "a" * 2001})
    assert big.status_code == 413


def test_message_post_stores_the_masked_text_never_the_raw(env):
    env.assistant.beat()
    sid = env.session()
    raw = {"text": "the code is 4 8 2 1", "attachments": [{"name": "req.txt", "text": "four eight two one"}]}
    assert env.call("POST", f"/sessions/{sid}/messages", json=raw).status_code == 202
    stored = env.assistant.messages(sid).items[0]["payload"]
    assert stored == {"text": "the code is [number withheld]", "attachments": [{"name": "req.txt", "text": "[number withheld]"}]}


def test_message_enqueues_one_turn_job(env):
    env.assistant.beat()
    sid = env.session()
    r = env.call("POST", f"/sessions/{sid}/messages", json={"text": "build a card agent"})
    assert r.status_code == 202 and env.turns.jobs == [(sid, r.json()["message_id"])]
    assert [m["role"] for m in env.assistant.messages(sid).items] == ["admin"]


def test_messages_page_returns_assistant_text_and_proposals_separately(env):
    sid = env.session()
    env.assistant.add_message(sid, "admin", {"text": "hi", "attachments": []})
    env.assistant.add_message(sid, "tool", {"tool": "catalogue.read", "ok": True})
    env.assistant.add_message(sid, "assistant", {"say": "Proposed a template."})
    items = env.call("GET", f"/sessions/{sid}/messages").json()["items"]
    assert [(i["role"], i["text"]) for i in items] == [("admin", "hi"), ("tool", "catalogue.read"), ("assistant", "Proposed a template.")]
    assert env.call("GET", f"/sessions/{sid}/proposals").json()["items"] == []


def test_messages_page_returns_tool_rows_with_ok(env):
    sid = env.session()
    env.assistant.add_message(sid, "admin", {"text": "hi", "attachments": []})
    env.assistant.add_message(sid, "tool", {"tool": "catalogue.read", "ok": True, "code": None})
    env.assistant.add_message(sid, "tool", {"tool": "draft.propose", "ok": False, "code": "invalid"})
    items = env.call("GET", f"/sessions/{sid}/messages").json()["items"]
    assert [(i["text"], i["ok"]) for i in items[1:]] == [("catalogue.read", True), ("draft.propose", False)]


def test_messages_without_after_are_the_newest_page_with_the_cap_value(env):
    """A chat longer than a page still shows its latest reply: the console polls without `after`."""
    sid = env.session()
    for i in range(105):
        env.assistant.add_message(sid, "admin", {"text": str(i), "attachments": []})
    env.assistant.add_message(sid, "assistant", {"say": "stopped", "code": "turn_tool_calls", "value": 8})
    page = env.call("GET", f"/sessions/{sid}/messages?limit=100").json()
    assert len(page["items"]) == 100 and page["items"][0]["text"] == "6" and page["next"] is None
    assert {k: page["items"][-1][k] for k in ("text", "code", "value")} == {"text": "stopped", "code": "turn_tool_calls", "value": 8}
    forward = env.call("GET", f"/sessions/{sid}/messages?after=0&limit=2").json()
    assert [i["text"] for i in forward["items"]] == ["0", "1"] and forward["next"]


def staged(env, sid, body=None, name="t_new", kind="template", base=None):
    s = env.assistant.session(sid)
    from synapse.policy.model import Subject
    from synapse.studio.assistant.tools import ToolContext
    ctx = ToolContext(s, Subject("staff-gateway", "internal", user=s.user, role=s.role), env.studio, env.assistant, env.chain,
                      stager=env.staging)
    return env.staging.propose(ctx, kind, name, base, body or {"title": "t", "a": 1})


def test_proposal_route_marks_come_from_code(env):
    sid = env.session()
    p = staged(env, sid, {"title": "x", "grants": ["request_freeze"]}, name="card_agent", kind="agent")
    got = env.call("GET", f"/sessions/{sid}/proposals/{p.id}").json()
    assert (got["risk"], got["risk_raising"], got["class"], got["status"]) == ("R0", False, "R0", "staged")
    assert {c["path"][0] for c in got["diff"]["changes"]} == {"title", "grants"}
    assert env.call("GET", f"/sessions/{sid}/proposals/{p.id}", BOB).status_code == 404
    other = env.session()
    assert env.call("GET", f"/sessions/{other}/proposals/{p.id}").status_code == 404


def test_accept_route_applies_selected_changes(env):
    sid = env.session()
    p = staged(env, sid)
    keep = next(c["id"] for c in p.diff["changes"] if c["path"] == ["title"])
    r = env.call("POST", f"/sessions/{sid}/proposals/{p.id}/accept", json={"change_ids": [keep], "if_match_rev": 0})
    assert r.status_code == 200 and env.store.get_draft("template", "t_new").body == {"title": "t"}
    assert env.call("POST", f"/sessions/{sid}/proposals/{p.id}/accept", BOB,
                    json={"change_ids": [keep], "if_match_rev": 0}).status_code == 404
    again = env.call("POST", f"/sessions/{sid}/proposals/{p.id}/accept", json={"change_ids": [keep], "if_match_rev": 0})
    assert again.status_code == 409
    q = staged(env, sid, name="t_two")
    assert env.call("POST", f"/sessions/{sid}/proposals/{q.id}/reject").status_code == 200
    assert env.store.get_draft("template", "t_two") is None


def test_proposals_route_lists_promote_order_of_accepted_drafts(env):
    sid = env.session()
    for name, kind in (("card_agent", "agent"), ("t_one", "template"), ("t_staged", "template")):
        p = staged(env, sid, {"title": "t"}, name=name, kind=kind)
        if name != "t_staged":
            ids = [c["id"] for c in p.diff["changes"]]
            assert env.call("POST", f"/sessions/{sid}/proposals/{p.id}/accept", json={"change_ids": ids, "if_match_rev": 0}).status_code == 200
    assert env.call("GET", f"/sessions/{sid}/proposals").json()["promote_order"] == [
        {"kind": "template", "name": "t_one"}, {"kind": "agent", "name": "card_agent"}]
    env.store.delete_draft("template", "t_one", expected_rev=1, actor="adm-0101")
    assert env.call("GET", f"/sessions/{sid}/proposals").json()["promote_order"] == [{"kind": "agent", "name": "card_agent"}]


def test_confirm_gate_request_only_by_admin_identity(env):
    env.store.create_draft("agent", "a", {"title": "x"}, actor="adm-0101")
    sid = env.session()
    s = env.assistant.session(sid)
    from synapse.policy.model import Subject
    from synapse.studio.assistant.tools import ToolContext
    req = env.staging.stage_gate_request(ToolContext(s, Subject("staff-gateway", user="adm-0101", role="admin"), env.studio,
                                                     env.assistant, env.chain), "agent", "a")
    url = f"/sessions/{sid}/gate-requests/{req['id']}/confirm"
    assert env.call("POST", url, None, peer="studio-assistant").status_code in (401, 403)
    assert env.store.list_versions("agent", "a", after=None, limit=5).items == ()
    assert env.call("POST", url, BOB).status_code == 404
    r = env.call("POST", url)
    assert r.status_code == 200 and env.store.get_version("agent", "a", r.json()["version"]).created_by == "adm-0101"


def test_tool_route_only_for_studio_assistant_identity(env):
    sid = env.session()
    env.turns.live.add(sid)
    body = {"session": sid, "args": {}}
    assert env.call("POST", "/tools/catalogue.read", None, peer="staff-gateway", json=body).status_code in (401, 403)
    assert env.call("POST", "/tools/catalogue.read", ALICE, peer="staff-gateway", json=body).status_code in (401, 403)
    r = env.call("POST", "/tools/catalogue.read", None, peer="studio-assistant", json=body)
    assert r.status_code == 200 and r.json()["ok"] is True and "floor" in r.json()["data"]
    off = env.call("POST", "/tools/approve", None, peer="studio-assistant", json=body).json()
    assert off == {"ok": False, "data": None, "code": "off_list"}


def test_tool_route_refuses_when_no_running_job_for_the_session(env):
    sid = env.session()
    r = env.call("POST", "/tools/catalogue.read", None, peer="studio-assistant", json={"session": sid, "args": {}})
    assert r.status_code == 409
    assert env.call("POST", "/tools/catalogue.read", None, peer="studio-assistant",
                    json={"session": "nope", "args": {}}).status_code == 404


ALLOWED_TO_ASSISTANT = {"studio.read", "studio.assistant_use", "studio.job_work", "health.read"}


def test_assistant_identity_cannot_do_staff_actions():
    """Sweep of the policy rows: studio-assistant is denied draft, submit, approve, activate and bind,
    and every other action except read and assistant_use. Rights beyond the rows come from the session's admin."""
    from synapse.policy.model import Context, Resource, Subject
    s = Subject("studio-assistant", "internal", user="adm-0101", role="admin")
    ctx = Context(now=NOW, wall=WALL)
    res = Resource("studio", attrs={"session_user": "adm-0101", "created_by": "adm-0101", "reason_code": "manual", "on": True})
    for a in ("studio.draft", "studio.submit", "studio.approve", "studio.activate", "studio.bind"):
        assert not policy_rows.decide(s, a, res, ctx).allow, a
    allowed = {a for a in policy_rows.ACTIONS if policy_rows.decide(s, a, res, ctx).allow}
    assert allowed == ALLOWED_TO_ASSISTANT


def test_status_route_reports_down_when_no_heartbeat(env):
    assert env.call("GET", "/status").json() == {"up": False, "heartbeat_age_s": None}
    env.assistant.beat()
    env.clock.t += timedelta(seconds=5)
    assert env.call("GET", "/status").json() == {"up": True, "heartbeat_age_s": 5.0}
    env.clock.t += timedelta(seconds=120)
    assert env.call("GET", "/status").json()["up"] is False


def test_routes_in_policy_rows_and_registered():
    mine = [r for r in R.ROUTES if r.path.startswith(R.BASE + "/assistant")]
    assert len(mine) == 14 and len({(r.method, r.path) for r in mine}) == 14
    for r in mine:
        assert r.action in policy_rows.ACTIONS and r.handler in R.HANDLERS
    assert {r.action for r in mine} == {"studio.assistant_use", "studio.submit", "studio.read", "studio.job_work"}
    assert next(r for r in mine if r.path.endswith("/tools/{tool}")).principal == "machine"


def test_studio_without_assistant(env):
    sid = env.session()
    r = env.call("POST", f"/sessions/{sid}/messages", json={"text": "hello"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "assistant_unavailable"
    assert env.assistant.messages(sid).items == () and env.turns.jobs == []
    assert env.http.get("/healthz", headers={"x-peer": "staff-gateway"}).status_code == 200
    env.store.create_draft("template", "t_one", {"title": "x"}, actor="adm-0101")
    out = subprocess.run([sys.executable, "-c", "import sys, synapse.studio.routes as r; "
                          "sys.exit(any(m in sys.modules for m in ('anthropic', 'synapse.studio.assistant.worker')))"],
                         capture_output=True, cwd=str(__import__("pathlib").Path(__file__).parents[1]))
    assert out.returncode == 0, out.stderr[-300:]


def test_retention_deletes_old_sessions(env):
    sid = env.session()
    env.assistant.add_message(sid, "admin", {"text": "hi", "attachments": []})
    env.clock.t += timedelta(days=31)
    assert env.assistant.purge_if_due(now=env.clock.t) == 1
    assert env.call("GET", f"/sessions/{sid}").status_code == 404
    assert env.store._db.execute("SELECT count(*) FROM assistant_messages").fetchone()[0] == 0


test_pasted_secret_blocks_message_and_stores_nothing = test_message_blocked_by_secret_scan_400_nothing_stored


def test_tool_route_uses_the_admins_current_role(env):
    sid = env.session()
    env.turns.live.add(sid)
    env.assistant_roles["adm-0101"] = "auditor"
    body = {"session": sid, "args": {"kind": "agent", "name": "a", "body": {"title": "x"}}}
    r = env.call("POST", "/tools/draft.propose", None, peer="studio-assistant", json=body)
    assert r.status_code == 200 and r.json()["code"] == "forbidden"
    env.assistant_roles["adm-0101"] = None
    assert env.call("POST", "/tools/catalogue.read", None, peer="studio-assistant", json={"session": sid, "args": {}}).status_code == 403


def test_one_pending_turn_per_session(env):
    env.assistant.beat()
    sid = env.session()
    assert env.call("POST", f"/sessions/{sid}/messages", json={"text": "first"}).status_code == 202
    again = env.call("POST", f"/sessions/{sid}/messages", json={"text": "second"})
    assert again.status_code == 409 and len(env.turns.jobs) == 1 and len(env.assistant.messages(sid).items) == 1
    env.assistant.add_message(sid, "tool", {"tool": "catalogue.read", "ok": True})
    assert env.call("POST", f"/sessions/{sid}/messages", json={"text": "third"}).status_code == 409
    env.assistant.add_message(sid, "assistant", {"say": "done"})
    assert env.call("POST", f"/sessions/{sid}/messages", json={"text": "fourth"}).status_code == 202
    other = env.session(BOB)
    assert env.call("POST", f"/sessions/{other}/messages", BOB, json={"text": "x"}).status_code == 202


def test_concurrent_posts_enqueue_exactly_one_turn(env):
    import threading
    env.assistant.beat()
    sid = env.session()
    bar, codes = threading.Barrier(2), []
    real = env.assistant.has_pending_turn

    def slow(s):
        r = real(s)
        try:
            bar.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass
        return r

    env.assistant.has_pending_turn = slow

    def go():
        codes.append(env.call("POST", f"/sessions/{sid}/messages", json={"text": "hi"}).status_code)

    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [202, 409] and len(env.turns.jobs) == 1
    assert len(env.assistant.messages(sid).items) == 1


def test_a_dead_worker_does_not_block_the_session_for_ever(env):
    env.assistant.beat()
    sid = env.session()
    assert env.call("POST", f"/sessions/{sid}/messages", json={"text": "first"}).status_code == 202
    env.clock.t += timedelta(minutes=11)
    env.assistant.beat()
    assert env.call("POST", f"/sessions/{sid}/messages", json={"text": "again"}).status_code == 202


def test_tool_route_denies_when_the_role_lookup_fails(env):
    sid = env.session()
    env.turns.live.add(sid)

    def down(user):
        raise OSError("directory down")

    for lookup in (down, lambda u: ""):
        object.__setattr__(env.svc, "roles", lookup)
        before = len([e for e in env.chain.rows if e.action == "studio.assistant_tool"])
        r = env.call("POST", "/tools/catalogue.read", None, peer="studio-assistant", json={"session": sid, "args": {}})
        assert r.status_code == 403
        rows = [e for e in env.chain.rows if e.action == "studio.assistant_tool"]
        assert len(rows) == before + 1 and (rows[-1].decision, rows[-1].reason, rows[-1].subject.user) == ("deny", "refused", "adm-0101")


def test_end_closes_only_an_open_session_is_idempotent_and_audited(env):
    sid = env.session()
    env.chain.rows.clear()
    assert env.call("DELETE", f"/sessions/{sid}").json()["status"] == "closed"
    assert [(e.action, e.decision) for e in env.chain.rows] == [("studio.assistant_use", "allow")]
    assert env.call("DELETE", f"/sessions/{sid}").json()["status"] == "closed"
    for status in ("ended_misuse", "ended_caps", "expired"):
        s = env.session()
        env.assistant.set_status(s, status)
        assert env.call("DELETE", f"/sessions/{s}").json()["status"] == status
