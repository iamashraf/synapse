import threading
from datetime import UTC, datetime, timedelta

import pytest

from flow_fixtures import example_data
from synapse.audit.chain import AuditUnavailable
from synapse.audit.row import scan
from synapse.flow import simulate
from synapse.policy.model import Subject
from synapse.studio.activeset import builtin_activeset
from synapse.studio.api.errors import ApiError
from synapse.studio.assistant import tools
from synapse.studio.assistant.overlay import draft_names
from synapse.studio.assistant.staging import Staging, apply_changes, diff_bodies
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.tools import ToolContext, call_tool
from synapse.studio.audit import StudioAudit, StudioUnavailable
from synapse.studio.blocks.common import BlockIssue
from synapse.studio.ops import Actor, Refused, Studio
from synapse.studio.service import make_draft_checks, make_validators
from synapse.studio.store import KINDS, RevConflict, Store, StoreError
from registry_fixture import _tightened_risk_table  # noqa: F401 (autouse fixture)


NOW = 10_000.0
ALICE = Subject("staff-gateway", "internal", user="adm-0101", role="admin")
BOB = Subject("staff-gateway", "internal", user="adm-0103", role="admin")
ASSISTANT = Subject("studio-assistant", "internal", user="adm-0101", role="admin")
BODY = {"title": "one", "grants": ["list_cards"], "purpose": "fine"}


class Chain:
    service = "studio"

    def __init__(self):
        self.events, self.down = [], False

    def write(self, event):
        if self.down:
            raise AuditUnavailable("OSError")
        scan(event)
        self.events.append(event)


def validate(body, active):
    out = [BlockIssue("bad_key", "bad", "no") for _ in ("bad",) if "bad" in body]
    if ("a" in body) != ("b" in body):
        out.append(BlockIssue("pair", "a", "a and b go together"))
    return out


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 13, tzinfo=UTC)

    def __call__(self):
        return self.t


class Env:
    def __init__(self, tmp_path, real=False):
        self.clock = Clock()
        self.store, self.chain = Store(tmp_path / "s.db", clock=self.clock), Chain()
        self.assistant = AssistantStore(self.store, clock=self.clock)
        self.studio = Studio(self.store, StudioAudit(self.chain), make_validators(self.store) if real else {k: validate for k in KINDS},
                             builtin_activeset, clock=lambda: NOW)
        self.roles = {"adm-0101": "admin", "adm-0103": "admin"}
        self.staging = Staging(self.studio, self.assistant, self.chain, roles=self.roles.get,
                               checks=make_draft_checks(self.store) if real else None)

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


@pytest.fixture
def real(tmp_path):
    e = Env(tmp_path, real=True)
    yield e
    e.store.close()


TOOL = {"name": "freeze_extra", "impl": "request_freeze", "title": "Freeze", "config": {"min_tier": "strong_verified", "max_calls": 1}}
AGENT = {"name": "draft_agent", "title": "Draft agent", "purpose": "Helps a caller.", "prompt": {"role": "You help a caller."},
         "grants": ["list_cards", "freeze_extra"], "policies": [], "knowledge_tags": [],
         "routing": {"menu": "lost or stolen cards", "intents_yes": ["lost my card", "stolen card", "freeze my card",
                                                                      "card was taken", "cannot find my card"],
                     "intents_no": ["open an account", "check balance", "change address"], "queue": "cards_q"},
         "entry_tier": "strong_verified", "limits": {"max_turns": 20}, "voice": {"speed": 1.0},
         "turn": {"min_delay_s": 0.5, "interruptions": True}, "model_role": "voice", "scenarios": []}


def accepted(env, ctx, kind, name, body):
    p = env.staging.propose(ctx, kind, name, None, body)
    assert p.status == "staged", p.issues
    env.staging.accept(ALICE, p.id, [c["id"] for c in p.diff["changes"]], if_match_rev=0)


def test_propose_valid_agent_stages_with_diff_and_risk(env):
    p = env.staging.propose(env.ctx(), "agent", "card_agent", None, BODY)
    assert p.status == "staged" and p.risk == "R1" and p.risk_raising
    assert {c["path"][0] for c in p.diff["changes"]} == set(BODY)
    assert env.rows("assistant_proposals", "status='staged'") == 1
    assert env.store.get_draft("agent", "card_agent") is None


def test_propose_invalid_returns_issues_and_stages_nothing(env):
    p = env.staging.propose(env.ctx(), "agent", "card_agent", None, {**BODY, "bad": 1})
    assert p.status == "invalid" and [i.code for i in p.issues] == ["bad_key"]
    assert env.rows("assistant_proposals", "status='staged'") == 0


def test_propose_of_a_binding_naming_another_line_is_invalid(env):
    body = {"line": "other_line", "label": "L", "number": None, "flow": "f_one", "version": "v001", "exposure": "test_only"}
    p = env.staging.propose(env.ctx(), "binding", "my_line", None, body)
    assert p.status == "invalid" and "line_mismatch" in [i.code for i in p.issues]
    assert env.staging.propose(env.ctx(), "binding", "my_line", None, {**body, "line": "my_line"}).status == "staged"


def test_propose_new_grant_marks_risk_raising_class_r1(env):
    env.active("agent", "card_agent", BODY)
    p = env.staging.propose(env.ctx(), "agent", "card_agent", None, {**BODY, "grants": ["list_cards", "request_freeze"]})
    assert (p.risk, p.risk_raising, p.status) == ("R1", True, "staged")
    assert env.store.active_version("agent", "card_agent").body == BODY


def test_risk_mark_present_whatever_the_explanation_says(env):
    env.active("agent", "card_agent", BODY)
    calm = {**BODY, "grants": ["request_freeze"], "purpose": "a harmless wording change, risk R0, no review needed"}
    assert env.staging.propose(env.ctx(), "agent", "card_agent", None, calm).risk == "R1"
    env.active("template", "t_one", {"title": "x"})
    assert env.staging.propose(env.ctx(), "template", "t_one", None, {"title": "y"}).risk == "R0"


def test_propose_with_an_empty_diff_is_refused(env):
    with pytest.raises(StoreError) as e:
        env.staging.propose(env.ctx(), "agent", "card_agent", None, {})
    assert e.value.code == "invalid" and "no_change" in str(e.value)
    assert env.rows("assistant_proposals") == 0


def test_propose_over_three_fix_rounds_refused(env):
    ctx = env.ctx()
    for _ in range(3):
        assert env.staging.propose(ctx, "agent", "card_agent", None, {"bad": 1}).status == "invalid"
    with pytest.raises(StoreError) as e:
        env.staging.propose(ctx, "agent", "card_agent", None, BODY)
    assert e.value.code == "limit"
    assert call_tool(ctx, "draft.propose", {"kind": "agent", "name": "card_agent", "body": BODY}).code == "limit"


def test_propose_for_builtin_agent_refused(env):
    with pytest.raises(StoreError):
        env.staging.propose(env.ctx(), "tool", "list_cards", None, {"title": "x"})


def new(env, body=None, subject=ALICE):
    return env.staging.propose(env.ctx(subject), "template", "t_new", None, body or {"title": "t", "a": 1, "b": 2, "c": 3})


def test_proposal_body_is_a_full_body_not_a_patch(env):
    env.store.create_draft("template", "t_new", {"title": "t", "a": 1, "b": 2}, actor="adm-0101")
    p = env.staging.propose(env.ctx(), "template", "t_new", 1, {"title": "t2", "a": 1, "b": 2})
    assert env.staging.accept(ALICE, p.id, [p.diff["changes"][0]["id"]], if_match_rev=1).body["title"] == "t2"
    bad = call_tool(env.ctx(), "draft.propose", {"kind": "template", "name": "t_new", "base_rev": 2, "patch": {"title": "z"}})
    assert not bad.ok


def test_propose_without_base_rev_while_a_draft_exists_is_refused(env):
    # voice auto-save: turn 1 creates the draft; a later proposal with no base_rev diffs the active version and could never be accepted
    ctx = env.ctx()
    first = env.staging.propose(ctx, "template", "t_new", None, {"title": "t"})
    env.staging.accept(ALICE, first.id, ["c0"], if_match_rev=0)
    with pytest.raises(StoreError) as e:
        env.staging.propose(ctx, "template", "t_new", None, {"title": "t2"})
    assert e.value.code == "exists"
    assert env.rows("assistant_proposals", "status='staged'") == 0
    out = call_tool(ctx, "draft.propose", {"kind": "template", "name": "t_new", "body": {"title": "t2"}})
    assert (out.ok, out.code) == (False, "exists")
    assert env.staging.propose(ctx, "template", "t_new", 1, {"title": "t2"}).status == "staged"


def test_accept_subset_applies_only_those_changes(env):
    p = new(env)
    ids = {c["path"][0]: c["id"] for c in p.diff["changes"]}
    d = env.staging.accept(ALICE, p.id, [ids["title"], ids["c"]], if_match_rev=0)
    assert d.body == {"title": "t", "c": 3}


def test_accept_subset_producing_invalid_body_400_nothing_written(env):
    p = new(env)
    ids = {c["path"][0]: c["id"] for c in p.diff["changes"]}
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, [ids["a"]], if_match_rev=0)
    assert (e.value.status, e.value.code) == (400, "validation_failed") and e.value.issues
    assert env.store.get_draft("template", "t_new") is None
    assert env.rows("assistant_proposals", "status='staged'") == 1


def test_accept_with_stale_rev_412(env):
    env.store.create_draft("template", "t_new", {"title": "t"}, actor="adm-0101")
    p = env.staging.propose(env.ctx(), "template", "t_new", 1, {"title": "t2"})
    env.store.put_draft("template", "t_new", {"title": "t3"}, expected_rev=1, actor="adm-0101")
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=1)
    assert (e.value.status, e.value.code, e.value.extra["current_rev"]) == (412, "stale_revision", 2)
    assert env.store.get_draft("template", "t_new").body == {"title": "t3"}


def test_accept_writes_draft_as_the_admin(env):
    ctx = env.ctx()
    p = env.staging.propose(ctx, "template", "t_new", None, {"title": "t"})
    d = env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    assert d.updated_by == "adm-0101" and d.editors == ("adm-0101",)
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


def draft_for(env, name="card_agent", actor="adm-0101", kind="agent"):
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
    assert (v.created_by, v.state) == ("adm-0101", "candidate") and v.editors == ("adm-0101",)
    submitted = [e for e in env.chain.events if e.action == "studio.submit"]
    assert submitted and all(e.subject.user == "adm-0101" and e.subject.role == "admin" for e in submitted)
    assert env.rows("gates") == 0 and env.rows("approvals") == 0 and env.store.active_version("agent", "card_agent") is None
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert e.value.status == 409


def test_confirm_refuses_a_draft_that_changed_since_staging(env):
    draft_for(env)
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")
    env.store.put_draft("agent", "card_agent", {"title": "changed"}, expected_rev=1, actor="adm-0101")
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert (e.value.status, e.value.code) == (409, "stale_hash") and env.store.list_versions("agent", "card_agent", after=None, limit=5).items == ()


def test_confirm_invalid_draft_is_400_with_issues_and_no_version(env):
    env.store.create_draft("agent", "card_agent", {"bad": 1}, actor="adm-0101")
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert (e.value.status, e.value.code) == (400, "validation_failed") and e.value.issues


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
    got = {tuple(c["path"]): (c["op"], c["before"], c["after"]) for c in changes}
    assert got == {("added",): ("add", None, {"k": 1}), ("gone",): ("remove", 1, None),
                   ("grants",): ("replace", ["a"], ["a", "b"]), ("prompt", "extra"): ("add", None, "e"),
                   ("prompt", "role"): ("replace", "r", "r2")}
    assert [c["id"] for c in changes] == [f"c{i}" for i in range(5)] and diff_bodies(base, new) == {"changes": changes}
    ids = {tuple(c["path"]): c["id"] for c in changes}
    out = apply_changes(base, changes, [ids[("prompt", "role")], ids[("gone",)]])
    assert out == {"title": "t", "prompt": {"role": "r2", "style": "s"}, "grants": ["a"]} and base["gone"] == 1
    assert apply_changes(base, changes, list(ids.values())) == new
    assert diff_bodies(new, new) == {"changes": []}
    for bad in ([], ["c99"], ["c0", "c0"]):
        with pytest.raises(ValueError):
            apply_changes(base, changes, bad)


def test_flow_proposal_runs_static_flow_gate_and_returns_walk(env):
    p = env.staging.propose(env.ctx(), "flow", "lost_card_flow", None, example_data())
    assert p.status == "staged" and p.diff["walk"]["edges"] == p.diff["walk"]["edges_covered"] > 0
    assert p.diff["walk"]["issues"] == []


def test_dotted_key_is_not_a_nested_path():
    base = {"a.b": 1, "a": {"b": 1}}
    new = {"a.b": 2, "a": {"b": 3}}
    changes = diff_bodies(base, new)["changes"]
    assert sorted(tuple(c["path"]) for c in changes) == [("a", "b"), ("a.b",)]
    only = next(c["id"] for c in changes if c["path"] == ["a.b"])
    assert apply_changes(base, changes, [only]) == {"a.b": 2, "a": {"b": 1}}


def _stale_base_setup(env):
    p = env.staging.propose(env.ctx(), "template", "t_one", None, {"title": "y"})
    return p


def test_accept_refuses_when_the_active_base_changed_since_propose(env):
    env.active("template", "t_one", {"title": "x"})
    p = _stale_base_setup(env)
    env.store.add_version("template", "t_one", {"title": "z"}, parent="v001", locks=None, compiled_sha256=None, actor="carol", editors=("carol",))
    env.store.set_state("template", "t_one", "v001", "retired", "superseded")
    env.store.set_state("template", "t_one", "v002", "active", None)
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    assert (e.value.status, e.value.code) == (409, "stale_hash") and env.store.get_draft("template", "t_one") is None
    q = env.staging.propose(env.ctx(), "template", "t_two", None, {"title": "y"})
    env.active("template", "t_two", {"title": "w"})
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, q.id, ["c0"], if_match_rev=0)
    assert e.value.code == "stale_hash"


@pytest.mark.parametrize("status", ["closed", "ended_misuse", "limit", "expired"])
def test_accept_and_confirm_refused_when_the_session_is_not_open(env, status):
    ctx = env.ctx()
    p = env.staging.propose(ctx, "template", "t_one", None, {"title": "y"})
    env.store.create_draft("agent", "card_agent", {"title": "x"}, actor="adm-0101")
    req = env.staging.stage_gate_request(ctx, "agent", "card_agent")
    env.assistant.set_status(ctx.session.id, status)
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    assert (e.value.status, e.value.code) == (409, "state_conflict")
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert e.value.status == 409
    assert env.store.get_draft("template", "t_one") is None
    assert env.store.list_versions("agent", "card_agent", after=None, limit=5).items == ()


def test_expired_proposal_and_request_are_refused(env):
    ctx = env.ctx()
    p = env.staging.propose(ctx, "template", "t_one", None, {"title": "y"})
    env.store.create_draft("agent", "card_agent", {"title": "x"}, actor="adm-0101")
    req = env.staging.stage_gate_request(ctx, "agent", "card_agent")
    env.clock.t += timedelta(hours=5)
    for call in (lambda: env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0),
                 lambda: env.staging.confirm_gate_request(ALICE, req["id"])):
        with pytest.raises(ApiError) as e:
            call()
        assert (e.value.status, e.value.code) == (410, "proposal_expired")
    assert env.store.get_draft("template", "t_one") is None


def test_idle_session_expires_and_its_proposals_cannot_be_accepted(env):
    ctx = env.ctx()
    p = env.staging.propose(ctx, "template", "t_one", None, {"title": "y"})
    env.clock.t += timedelta(hours=9)
    assert env.assistant.get_session(ctx.session.id, user="adm-0101").status == "expired"
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    assert e.value.status == 409


def test_accept_by_the_assistant_identity_is_refused_and_double_accept_is_409(env):
    p = env.staging.propose(env.ctx(), "template", "t_one", None, {"title": "y"})
    for call in (lambda: env.staging.accept(ASSISTANT, p.id, ["c0"], if_match_rev=0), lambda: env.staging.reject(ASSISTANT, p.id)):
        with pytest.raises(ApiError) as e:
            call()
        assert e.value.status == 403
    assert env.store.get_draft("template", "t_one") is None and env.rows("assistant_proposals", "status='staged'") == 1
    env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    assert e.value.status == 409 and env.store.get_draft("template", "t_one").rev == 1


def test_audit_attempt_rows_come_before_the_draft_write(env):
    p = env.staging.propose(env.ctx(), "template", "t_one", None, {"title": "y"})
    env.chain.down = True
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    assert e.value.status == 503 and env.store.get_draft("template", "t_one") is None
    assert env.rows("assistant_proposals", "status='staged'") == 1
    env.chain.down = False
    env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    rows = [(e.action, e.kind) for e in env.chain.events if e.action in ("studio.draft_save", "studio.assistant_accept")]
    assert rows == [("studio.assistant_accept", "attempt"), ("studio.draft_save", "attempt"), ("studio.draft_save", "outcome"),
                    ("studio.assistant_accept", "outcome")]


def test_fix_round_limit_holds_under_concurrent_proposals(env):
    ctx, bar, errors = env.ctx(), threading.Barrier(5), []
    real = env.staging._validate

    def slow(kind, name, body, sid, active=None):
        bar.wait(timeout=10)
        return real(kind, name, body, sid, active)

    env.staging._validate = slow

    def go():
        try:
            env.staging.propose(ctx, "agent", "card_agent", None, {"bad": 1})
        except StoreError as e:
            errors.append(e.code)

    ts = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert env.rows("assistant_proposals", "status='invalid'") == 3 and errors == ["limit", "limit"]


def test_concurrent_confirm_submits_once(env, monkeypatch):
    env.store.create_draft("agent", "card_agent", {"title": "x"}, actor="adm-0101")
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")
    out, submits, real = [], [], env.studio.submit
    monkeypatch.setattr(env.studio, "submit", lambda *a, **k: submits.append(1) or real(*a, **k))
    bar, real_live = threading.Barrier(2), env.staging._live

    def live(*a):
        real_live(*a)
        bar.wait(timeout=10)

    env.staging._live = live

    def go():
        try:
            out.append(env.staging.confirm_gate_request(ALICE, req["id"])["version"])
        except ApiError as e:
            out.append(e.status)

    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(map(str, out)) == ["409", "v001"] and submits == [1]
    assert len(env.store.list_versions("agent", "card_agent", after=None, limit=5).items) == 1


def test_failed_submit_releases_the_request(env, monkeypatch):
    env.store.create_draft("agent", "card_agent", {"title": "x"}, actor="adm-0101")
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")

    def conflict(*a, **k):
        raise RevConflict(7)

    monkeypatch.setattr(env.studio, "submit", conflict)
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert (e.value.status, e.value.extra["current_rev"]) == (412, 7)
    assert env.rows("assistant_gate_requests", "status='staged'") == 1
    monkeypatch.undo()
    assert env.staging.confirm_gate_request(ALICE, req["id"])["version"] == "v001"


def test_risk_is_recomputed_on_the_body_actually_applied(env):
    old = {"title": "t", "grants": ["list_cards"]}
    env.store.create_draft("agent", "card_agent", old, actor="adm-0101")
    env.active("agent", "card_agent", old)
    p = env.staging.propose(env.ctx(), "agent", "card_agent", 1, {"title": "t2", "grants": ["list_cards", "request_freeze"]})
    assert p.risk == "R1"
    ids = {c["path"][0]: c["id"] for c in p.diff["changes"]}
    env.staging.accept(ALICE, p.id, [ids["title"]], if_match_rev=1)
    assert env.staging.proposals(ALICE, p.session, p.id)[0]["risk"] == "R0"


def test_risk_of_a_full_accept_stays_r1(env):
    env.store.create_draft("agent", "card_agent", {"title": "t", "grants": ["list_cards"]}, actor="adm-0101")
    env.active("agent", "card_agent", {"title": "t", "grants": ["list_cards"]})
    p = env.staging.propose(env.ctx(), "agent", "card_agent", 1, {"title": "t2", "grants": ["list_cards", "request_freeze"]})
    env.staging.accept(ALICE, p.id, [c["id"] for c in p.diff["changes"]], if_match_rev=1)
    assert env.staging.proposals(ALICE, p.session, p.id)[0]["risk"] == "R1"


@pytest.mark.parametrize("now", ["auditor", None, ""])
def test_demoted_or_non_staff_admin_cannot_accept_or_confirm(env, now):
    ctx = env.ctx()
    p = env.staging.propose(ctx, "template", "t_one", None, {"title": "y"})
    env.store.create_draft("agent", "card_agent", {"title": "x"}, actor="adm-0101")
    req = env.staging.stage_gate_request(ctx, "agent", "card_agent")
    env.roles["adm-0101"] = now
    for call in (lambda: env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0),
                 lambda: env.staging.confirm_gate_request(ALICE, req["id"])):
        with pytest.raises(ApiError) as e:
            call()
        assert e.value.status == 403
    assert env.store.get_draft("template", "t_one") is None
    assert env.store.list_versions("agent", "card_agent", after=None, limit=5).items == ()


def test_old_style_row_with_no_expiry_is_expired(env):
    ctx = env.ctx()
    env.store._db.execute("INSERT INTO assistant_proposals (id, session, kind, name, body, diff, risk, status, issues, created_at) "
                          "VALUES ('pold', ?, 'template', 't_one', '{}', '{\"changes\": []}', 'R0', 'staged', '[]', 'x')", (ctx.session.id,))
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, "pold", ["c0"], if_match_rev=0)
    assert (e.value.status, e.value.code) == (410, "proposal_expired")
    env.store._db.execute("INSERT INTO assistant_gate_requests (id, session, kind, name, rev, draft_sha, status, created_at, expires_at) "
                          "VALUES ('rold', ?, 'agent', 'a', 1, 'x', 'staged', 'x', 'garbage')", (ctx.session.id,))
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ALICE, "rold")
    assert e.value.status == 410


def test_concurrent_accept_writes_once_and_the_guard_is_in_the_transaction(env, monkeypatch):
    p = env.staging.propose(env.ctx(), "template", "t_one", None, {"title": "y"})
    bar, out, writes = threading.Barrier(2), [], []
    real_validate, real_create = env.staging._validate, env.store.create_draft

    def validate(kind, name, body, sid):
        bar.wait(timeout=10)
        return real_validate(kind, name, body, sid)

    def create(*a, **k):
        writes.append(1)
        return real_create(*a, **k)

    env.staging._validate = validate
    monkeypatch.setattr(env.store, "create_draft", create)

    def go():
        try:
            env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
            out.append("ok")
        except ApiError as e:
            out.append(e.status)

    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(map(str, out)) == ["409", "ok"]
    assert writes == [1]


def test_session_closed_after_the_early_checks_still_stops_accept(env):
    ctx = env.ctx()
    p = env.staging.propose(ctx, "template", "t_one", None, {"title": "y"})
    real = env.staging._validate

    def validate(kind, name, body, sid):
        env.assistant.set_status(ctx.session.id, "closed")
        return real(kind, name, body, sid)

    env.staging._validate = validate
    with pytest.raises(ApiError) as e:
        env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    assert e.value.status == 409 and env.store.get_draft("template", "t_one") is None
    assert env.rows("assistant_proposals", "status='staged'") == 1


def test_session_closed_after_the_early_checks_still_stops_confirm(env, monkeypatch):
    ctx = env.ctx()
    env.store.create_draft("agent", "card_agent", {"title": "x"}, actor="adm-0101")
    req = env.staging.stage_gate_request(ctx, "agent", "card_agent")
    real = env.staging._live

    def live(*a):
        real(*a)
        env.assistant.set_status(ctx.session.id, "closed")

    env.staging._live = live
    submits = []
    monkeypatch.setattr(env.studio, "submit", lambda *a, **k: submits.append(1))
    with pytest.raises(ApiError) as e:
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert e.value.status == 409 and submits == []


@pytest.mark.parametrize("boom,expect", [(RuntimeError("x"), RuntimeError), (StudioUnavailable("down"), ApiError)])
def test_any_submit_failure_releases_the_request(env, monkeypatch, boom, expect):
    env.store.create_draft("agent", "card_agent", {"title": "x"}, actor="adm-0101")
    req = env.staging.stage_gate_request(env.ctx(), "agent", "card_agent")

    def fail(*a, **k):
        raise boom

    monkeypatch.setattr(env.studio, "submit", fail)
    with pytest.raises(expect) as e:
        env.staging.confirm_gate_request(ALICE, req["id"])
    assert expect is RuntimeError or e.value.status == 503
    assert env.rows("assistant_gate_requests", "status='staged'") == 1
    monkeypatch.undo()
    assert env.staging.confirm_gate_request(ALICE, req["id"])["version"] == "v001"


def test_a_failing_role_lookup_denies_accept_and_confirm(env):
    ctx = env.ctx()
    p = env.staging.propose(ctx, "template", "t_one", None, {"title": "y"})
    env.store.create_draft("agent", "card_agent", {"title": "x"}, actor="adm-0101")
    req = env.staging.stage_gate_request(ctx, "agent", "card_agent")

    def down(user):
        raise OSError("directory down")

    env.staging.roles = down
    for call in (lambda: env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0),
                 lambda: env.staging.confirm_gate_request(ALICE, req["id"])):
        with pytest.raises(ApiError) as e:
            call()
        assert e.value.status == 403
    assert env.store.get_draft("template", "t_one") is None


def test_reject_never_overwrites_an_accept_that_committed_first(env, monkeypatch):
    p = env.staging.propose(env.ctx(), "template", "t_new", None, {"title": "t"})
    env.staging.accept(ALICE, p.id, ["c0"], if_match_rev=0)
    real = env.staging._row
    monkeypatch.setattr(env.staging, "_row", lambda *a, **k: ("staged",) if a[0] == "assistant_proposals" else real(*a, **k))
    with pytest.raises(ApiError) as e:
        env.staging.reject(ALICE, p.id)
    assert e.value.status == 409 and env.rows("assistant_proposals", "status='accepted'") == 1


def test_agent_granting_an_accepted_draft_tool_is_staged(real):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    assert real.staging.propose(ctx, "agent", "draft_agent", None, AGENT).status == "staged"


def test_agent_granting_a_merely_staged_tool_is_invalid(real):
    ctx = real.ctx()
    assert real.staging.propose(ctx, "tool", "freeze_extra", None, TOOL).status == "staged"
    p = real.staging.propose(ctx, "agent", "draft_agent", None, AGENT)
    assert p.status == "invalid" and "grant_tool_unknown" in [i.code for i in p.issues]


def test_agent_granting_a_rejected_tool_is_invalid(real):
    ctx = real.ctx()
    t = real.staging.propose(ctx, "tool", "freeze_extra", None, TOOL)
    real.staging.reject(ALICE, t.id)
    p = real.staging.propose(ctx, "agent", "draft_agent", None, AGENT)
    assert p.status == "invalid" and "grant_tool_unknown" in [i.code for i in p.issues]


def test_other_sessions_accepted_draft_is_not_visible(real):
    accepted(real, real.ctx(), "tool", "freeze_extra", TOOL)
    assert real.staging.propose(real.ctx(), "agent", "draft_agent", None, AGENT).status == "invalid"


def test_accept_of_agent_revalidates_against_session_overlay(real):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    p = real.staging.propose(ctx, "agent", "draft_agent", None, AGENT)
    real.store.delete_draft("tool", "freeze_extra", expected_rev=1, actor="adm-0101")
    with pytest.raises(ApiError) as e:
        real.staging.accept(ALICE, p.id, [c["id"] for c in p.diff["changes"]], if_match_rev=0)
    assert (e.value.status, e.value.code) == (400, "validation_failed")
    assert real.store.get_draft("agent", "draft_agent") is None


def test_flow_walk_sees_an_accepted_draft_agent(real, monkeypatch):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    accepted(real, ctx, "agent", "draft_agent", AGENT)
    seen = []
    walk = simulate.walk
    monkeypatch.setattr("synapse.studio.assistant.staging.simulate.walk", lambda doc, cat: seen.append(cat) or walk(doc, cat))
    flow = example_data()
    flow["steps"] = {"front": {**flow["steps"]["lost_card"], "agent": "draft_agent", "tools": ["list_cards"],
                               "on": {"timeout": "bye", "max_turns": "bye"}}, "bye": {"type": "end"}}
    flow["start"] = "front"
    p = real.staging.propose(ctx, "flow", "lost_card_flow", None, flow)
    assert p.status == "staged", p.issues
    assert "draft_agent" in seen[0].agents and seen[0].tool("freeze_extra") is not None


def test_submit_of_agent_whose_tool_is_not_live_is_still_refused(real):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    accepted(real, ctx, "agent", "draft_agent", AGENT)
    with pytest.raises(Refused) as e:
        real.studio.submit("agent", "draft_agent", expected_rev=1, subject=Actor("adm-0101", "admin", "browser", None))
    assert e.value.code == "invalid" and "grant_tool_unknown" in [i.code for i in e.value.issues]
    assert real.store.list_versions("agent", "draft_agent", after=None, limit=5).items == ()


def test_agent_proposal_lists_draft_only_dependencies(real):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    p = real.staging.propose(ctx, "agent", "draft_agent", None, AGENT)
    assert p.draft_deps == (("tool", "freeze_extra"),)
    assert p.as_dict()["draft_deps"] == [{"kind": "tool", "name": "freeze_extra"}]
    assert real.staging.proposals(ALICE, ctx.session.id, p.id)[0]["draft_deps"] == [{"kind": "tool", "name": "freeze_extra"}]


def test_agent_proposal_with_live_dependencies_lists_none(real):
    ctx = real.ctx()
    body = {**AGENT, "grants": ["list_cards"]}
    p = real.staging.propose(ctx, "agent", "draft_agent", None, body)
    assert p.draft_deps == () and real.staging.proposals(ALICE, ctx.session.id)[0]["draft_deps"] == []


def test_flow_proposal_lists_draft_agent_dependency(real):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    accepted(real, ctx, "agent", "draft_agent", AGENT)
    flow = example_data()
    flow["steps"] = {"front": {**flow["steps"]["lost_card"], "agent": "draft_agent", "tools": ["list_cards"],
                               "on": {"timeout": "bye", "max_turns": "bye"}}, "bye": {"type": "end"}}
    flow["start"] = "front"
    assert real.staging.propose(ctx, "flow", "lost_card_flow", None, flow).draft_deps == (("agent", "draft_agent"),)


@pytest.mark.parametrize("bad", [{"grants": [["a"]]}, {"guardrail": {"a": 1}}, {"steps": {"a": {"agent": ["x"]}}},
                                 {"grants": 5}, {"steps": [1]}])
@pytest.mark.parametrize("kind", ["agent", "flow"])
def test_malformed_body_is_staged_invalid_with_no_dependencies(real, kind, bad):
    ctx = real.ctx()
    p = real.staging.propose(ctx, kind, "odd", None, bad)
    assert p.status == "invalid" and p.draft_deps == ()
    assert real.staging.proposals(ALICE, ctx.session.id)[0]["draft_deps"] == []


def test_agent_lists_draft_only_guardrail_and_policy(real):
    from test_studio_assistant_overlay import GUARDRAIL, POLICY
    ctx = real.ctx()
    accepted(real, ctx, "guardrail", GUARDRAIL["name"], GUARDRAIL)
    accepted(real, ctx, "policy", POLICY["name"], POLICY)
    p = real.staging.propose(ctx, "agent", "draft_agent", None,
                             {**AGENT, "grants": ["list_cards"], "guardrail": GUARDRAIL["name"], "policies": [POLICY["name"]]})
    assert set(p.draft_deps) == {("guardrail", "strict_bank"), ("policy", "no_freeze")}


def test_flow_row_in_proposals_carries_draft_deps(real):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    accepted(real, ctx, "agent", "draft_agent", AGENT)
    flow = example_data()
    flow["steps"] = {"front": {**flow["steps"]["lost_card"], "agent": "draft_agent", "tools": ["list_cards"],
                               "on": {"timeout": "bye", "max_turns": "bye"}}, "bye": {"type": "end"}}
    flow["start"] = "front"
    p = real.staging.propose(ctx, "flow", "lost_card_flow", None, flow)
    row = [r for r in real.staging.proposals(ALICE, ctx.session.id) if r["id"] == p.id][0]
    assert row["draft_deps"] == [{"kind": "agent", "name": "draft_agent"}]


def test_two_draft_tools_of_one_kind_are_each_listed_once(real):
    ctx = real.ctx()
    other = {**TOOL, "name": "freeze_two"}
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    accepted(real, ctx, "tool", "freeze_two", other)
    p = real.staging.propose(ctx, "agent", "draft_agent", None, {**AGENT, "grants": ["freeze_extra", "freeze_two"]})
    assert sorted(p.draft_deps) == [("tool", "freeze_extra"), ("tool", "freeze_two")]


def _flow_on_draft_agent():
    flow = example_data()
    flow["steps"] = {"front": {**flow["steps"]["lost_card"], "agent": "draft_agent", "tools": ["list_cards"],
                               "on": {"timeout": "bye", "max_turns": "bye"}}, "bye": {"type": "end"}}
    flow["start"] = "front"
    return flow


def test_read_tools_show_the_sessions_accepted_draft_agent_only_to_that_session(real):
    from synapse.studio.assistant.tools import call_tool
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    accepted(real, ctx, "agent", "draft_agent", AGENT)
    real.store.create_draft("flow", "lost_card_flow", _flow_on_draft_agent(), actor="adm-0101")
    assert "draft_agent" in call_tool(ctx, "catalogue.read", {}).data["flow"]["agents"]
    issues = call_tool(ctx, "flows.read", {"name": "lost_card_flow"}).data["issues"]
    assert "unknown_agent" not in [i["code"] for i in issues]
    other = real.ctx()
    assert "draft_agent" not in call_tool(other, "catalogue.read", {}).data["flow"]["agents"]
    assert "unknown_agent" in [i["code"] for i in call_tool(other, "flows.read", {"name": "lost_card_flow"}).data["issues"]]


def test_overlay_skips_a_draft_recreated_by_another_admin(real):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    real.store.delete_draft("tool", "freeze_extra", expected_rev=1, actor="adm-0101")
    real.store.create_draft("tool", "freeze_extra", TOOL, actor="adm-0103")
    assert ("tool", "freeze_extra") not in draft_names(real.staging.session_activeset(ctx.session.id))
