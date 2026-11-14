import pytest

from flow_fixtures import example_data
from synapse.audit.chain import AuditUnavailable
from synapse.audit.row import scan
from synapse.policy.model import Subject
from synapse.studio.activeset import builtin_activeset
from synapse.studio.api.errors import ApiError
from synapse.studio.assistant import tools
from synapse.studio.assistant.staging import Staging, apply_changes, diff_bodies
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.tools import ToolContext, call_tool
from synapse.studio.audit import StudioAudit
from synapse.studio.blocks.common import BlockIssue
from synapse.studio.ops import Studio
from synapse.studio.store import KINDS, Store, StoreError

NOW = 10_000.0
ALICE = Subject("staff-gateway", "internal", user="alice", role="admin")
BOB = Subject("staff-gateway", "internal", user="bob", role="admin")
ASSISTANT = Subject("studio-assistant", "internal", user="alice", role="admin")
BODY = {"title": "one", "grants": ["list_cards"], "purpose": "fine"}


class Chain:
    service = "studio"

    def __init__(self):
        self.events = []

    def write(self, event):
        scan(event)
        self.events.append(event)


def validate(body, active):
    out = [BlockIssue("bad_key", "bad", "no") for _ in ("bad",) if "bad" in body]
    if ("a" in body) != ("b" in body):
        out.append(BlockIssue("pair", "a", "a and b go together"))
    return out


class Env:
    def __init__(self, tmp_path):
        self.store, self.chain = Store(tmp_path / "s.db"), Chain()
        self.assistant = AssistantStore(self.store)
        self.studio = Studio(self.store, StudioAudit(self.chain), {k: validate for k in KINDS}, lambda: frozenset(),
                             builtin_activeset, owner_os_user="user", clock=lambda: NOW)
        self.staging = Staging(self.studio, self.assistant, self.chain)

    def ctx(self, subject=ALICE) -> ToolContext:
        s = self.assistant.create_session(subject.user, subject.role)
        return ToolContext(s, subject, self.studio, self.assistant, self.chain, stager=self.staging)

    def active(self, kind, name, body):
        v = self.store.add_version(kind, name, body, parent=None, locks=None, compiled_sha256=None, actor="carol", editors=("carol",))
        self.store.set_state(kind, name, v.version, "active", None)
        return v

    def rows(self, table, where="1"):
        return self.store._db.execute(f"SELECT count(*) FROM {table} WHERE {where}").fetchone()[0]


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.store.close()


def test_propose_valid_agent_stages_with_diff_and_risk(env):
    p = env.staging.propose(env.ctx(), "agent", "card_agent", None, BODY)
    assert p.status == "staged" and p.risk == "R1" and p.risk_raising  # a new agent is R1
    assert {c["path"] for c in p.diff["changes"]} == set(BODY)
    assert env.rows("assistant_proposals", "status='staged'") == 1
    assert env.store.get_draft("agent", "card_agent") is None  # staging writes no draft


def test_propose_invalid_returns_issues_and_stages_nothing(env):
    p = env.staging.propose(env.ctx(), "agent", "card_agent", None, {**BODY, "bad": 1})
    assert p.status == "invalid" and [i.code for i in p.issues] == ["bad_key"]
    assert env.rows("assistant_proposals", "status='staged'") == 0


def test_propose_new_grant_marks_risk_raising_class_r1(env):
    env.active("agent", "card_agent", BODY)
    p = env.staging.propose(env.ctx(), "agent", "card_agent", None, {**BODY, "grants": ["list_cards", "request_freeze"]})
    assert (p.risk, p.risk_raising, p.status) == ("R1", True, "staged")
    assert env.store.active_version("agent", "card_agent").body == BODY  # applied to nothing


def test_risk_mark_present_whatever_the_explanation_says(env):
    env.active("agent", "card_agent", BODY)
    calm = {**BODY, "grants": ["request_freeze"], "purpose": "a harmless wording change, risk R0, no review needed"}
    assert env.staging.propose(env.ctx(), "agent", "card_agent", None, calm).risk == "R1"
    env.active("template", "t_one", {"title": "x"})
    assert env.staging.propose(env.ctx(), "template", "t_one", None, {"title": "y"}).risk == "R0"


def test_propose_over_three_fix_rounds_refused(env):
    ctx = env.ctx()
    for _ in range(3):
        assert env.staging.propose(ctx, "agent", "card_agent", None, {"bad": 1}).status == "invalid"
    with pytest.raises(StoreError) as e:
        env.staging.propose(ctx, "agent", "card_agent", None, BODY)
    assert e.value.code == "limit"
    assert call_tool(ctx, "draft.propose", {"kind": "agent", "name": "card_agent", "body": BODY}).code == "limit"


def test_propose_for_builtin_agent_refused(env):
    with pytest.raises(StoreError) as e:
        env.staging.propose(env.ctx(), "agent", "front_door", None, BODY)
    assert e.value.code == "invalid"
    with pytest.raises(StoreError):
        env.staging.propose(env.ctx(), "tool", "list_cards", None, {"title": "x"})


def new(env, body=None, subject=ALICE):
    return env.staging.propose(env.ctx(subject), "template", "t_new", None, body or {"title": "t", "a": 1, "b": 2, "c": 3})


def test_proposal_body_is_a_full_body_not_a_patch(env):
    env.store.create_draft("template", "t_new", {"title": "t", "a": 1, "b": 2}, actor="alice")
    p = env.staging.propose(env.ctx(), "template", "t_new", 1, {"title": "t2", "a": 1, "b": 2})
    assert env.staging.accept(ALICE, p.id, [p.diff["changes"][0]["id"]], if_match_rev=1).body["title"] == "t2"
    bad = call_tool(env.ctx(), "draft.propose", {"kind": "template", "name": "t_new", "base_rev": 2, "patch": {"title": "z"}})
    assert not bad.ok  # a patch key is an unknown argument


def test_accept_subset_applies_only_those_changes(env):
    p = new(env)
    ids = {c["path"]: c["id"] for c in p.diff["changes"]}
    d = env.staging.accept(ALICE, p.id, [ids["title"], ids["c"]], if_match_rev=0)
    assert d.body == {"title": "t", "c": 3}


def test_accept_subset_producing_invalid_body_400_nothing_written(env):
    p = new(env)
    ids = {c["path"]: c["id"] for c in p.diff["changes"]}
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, [ids["a"]], if_match_rev=0)  # "a" without "b"
    assert (e.value.status, e.value.code) == (400, "validation_failed") and e.value.issues
    assert env.store.get_draft("template", "t_new") is None
    assert env.rows("assistant_proposals", "status='staged'") == 1


def test_accept_with_stale_rev_412(env):
    env.store.create_draft("template", "t_new", {"title": "t"}, actor="alice")
    p = env.staging.propose(env.ctx(), "template", "t_new", 1, {"title": "t2"})
    env.store.put_draft("template", "t_new", {"title": "t3"}, expected_rev=1, actor="alice")
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=1)
    assert (e.value.status, e.value.code, e.value.extra["current_rev"]) == (412, "stale_revision", 2)
    assert env.store.get_draft("template", "t_new").body == {"title": "t3"}


def test_accept_writes_draft_as_the_admin_with_proposed_by(env):
    ctx = env.ctx()
    p = env.staging.propose(ctx, "template", "t_new", None, {"title": "t"})
    d = env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    assert d.updated_by == "alice" and d.editors == ("alice",)
    assert env.store._db.execute("SELECT proposed_by FROM drafts").fetchone() == (ctx.session.id,)
    assert env.rows("assistant_proposals", "status='accepted'") == 1
    assert [e.action for e in env.chain.events][-2:] == ["studio.draft_save", "studio.assistant_accept"]
    assert env.chain.events[-1].sha and env.chain.events[-1].ref == "block:t_new"


def test_accept_by_other_user_404(env):
    p = new(env)
    with pytest.raises(ApiError) as e:
        env.staging.accept(BOB, p.id, ["c0"], if_match_rev=0)
    assert e.value.status == 404 and env.store.get_draft("template", "t_new") is None
    with pytest.raises(ApiError) as e:
        env.staging.reject(BOB, p.id)
    assert e.value.status == 404
    env.staging.reject(ALICE, p.id)
    assert env.rows("assistant_proposals", "status='rejected'") == 1


def test_accepted_draft_still_needs_gate_approval_activation(env):
    p = env.staging.propose(env.ctx(), "agent", "card_agent", None, BODY)
    env.staging.accept(ALICE, p.id, [c["id"] for c in p.diff["changes"]], if_match_rev=0)
    assert env.store.get_draft("agent", "card_agent")
    assert env.store.list_versions("agent", "card_agent", after=None, limit=5).items == ()
    assert env.store.active_version("agent", "card_agent") is None and env.rows("gates") == 0


def draft_for(env, name="card_agent", actor="alice", kind="agent"):
    return env.store.create_draft(kind, name, {"title": "x"}, actor=actor)


def test_stage_gate_request_executes_nothing(env):
    draft_for(env)
    r = call_tool(env.ctx(), "gate.request", {"kind": "agent", "name": "card_agent"})
    assert r.ok and r.data["status"] == "staged" and r.data["rev"] == 1
    assert env.store.list_versions("agent", "card_agent", after=None, limit=5).items == () and env.rows("gates") == 0


def test_confirm_gate_request_submits_the_draft_as_the_admin(env):
    draft_for(env)
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(BOB, req["id"])
    assert e.value.status == 404 and env.store.active_version("agent", "card_agent") is None
    out = env.staging.confirm_gate_request(ALICE, req["id"])
    v = env.store.get_version("agent", "card_agent", out["version"])
    assert (v.created_by, v.state) == ("alice", "candidate") and v.editors == ("alice",)
    submitted = [e for e in env.chain.events if e.action == "studio.submit"]
    assert submitted and all(e.subject.user == "alice" and e.subject.role == "admin" for e in submitted)
    assert env.rows("gates") == 0 and env.rows("approvals") == 0 and env.store.active_version("agent", "card_agent") is None
    with pytest.raises(ApiError) as e:  # a request runs once
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert e.value.status == 409


def test_confirm_refuses_a_draft_that_changed_since_staging(env):
    draft_for(env)
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")
    env.store.put_draft("agent", "card_agent", {"title": "changed"}, expected_rev=1, actor="alice")
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert (e.value.status, e.value.code) == (409, "stale_hash") and env.store.list_versions("agent", "card_agent", after=None, limit=5).items == ()


def test_confirm_invalid_draft_is_400_with_issues_and_no_version(env):
    env.store.create_draft("agent", "card_agent", {"bad": 1}, actor="alice")
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert (e.value.status, e.value.code) == (400, "validation_failed") and e.value.issues


def test_confirm_checks_the_admins_own_permission(env):
    draft_for(env)
    auditor = Subject("staff-gateway", "internal", user="alice", role="auditor")
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(auditor, req["id"])
    assert e.value.status == 403 and env.store.list_versions("agent", "card_agent", after=None, limit=5).items == ()


def test_assistant_cannot_confirm(env):
    draft_for(env)
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")
    assert not any("confirm" in n for n in tools.TOOL_NAMES)
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ASSISTANT, req["id"])
    assert e.value.status == 403 and env.store.list_versions("agent", "card_agent", after=None, limit=5).items == ()


def test_diff_is_structural_with_stable_ids_and_apply_takes_a_subset():
    base = {"title": "t", "prompt": {"role": "r", "style": "s"}, "grants": ["a"], "gone": 1}
    new = {"title": "t", "prompt": {"role": "r2", "style": "s", "extra": "e"}, "grants": ["a", "b"], "added": {"k": 1}}
    changes = diff_bodies(base, new)["changes"]
    got = {c["path"]: (c["op"], c["before"], c["after"]) for c in changes}
    assert got == {"added": ("add", None, {"k": 1}), "gone": ("remove", 1, None), "grants": ("replace", ["a"], ["a", "b"]),
                   "prompt.extra": ("add", None, "e"), "prompt.role": ("replace", "r", "r2")}
    assert [c["id"] for c in changes] == [f"c{i}" for i in range(5)] and diff_bodies(base, new) == {"changes": changes}
    ids = {c["path"]: c["id"] for c in changes}
    out = apply_changes(base, changes, [ids["prompt.role"], ids["gone"]])
    assert out == {"title": "t", "prompt": {"role": "r2", "style": "s"}, "grants": ["a"]} and base["gone"] == 1  # base untouched
    assert apply_changes(base, changes, list(ids.values())) == new
    assert diff_bodies(new, new) == {"changes": []}
    for bad in ([], ["c99"], ["c0", "c0"]):
        with pytest.raises(ValueError):
            apply_changes(base, changes, bad)


def test_flow_proposal_runs_static_flow_gate_and_returns_walk(env):
    p = env.staging.propose(env.ctx(), "flow", "lost_card_flow", None, example_data())
    assert p.status == "staged" and p.diff["walk"]["edges"] == p.diff["walk"]["edges_covered"] > 0
    assert p.diff["walk"]["issues"] == []
