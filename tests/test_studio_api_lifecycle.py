import json
"""The lifecycle routes over HTTP (plan 2026-11-28): create, test, publish, gate, promote to test and live, roll back,
retire, disable, kill switch, history. No four-eyes: one admin may do every step; step-up, hashes and audit stay."""
import re
import threading
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from flow_fixtures import example_data
from synapse.studio import routes as R
from seeded import activeset as seeded_activeset  # the built-in tools and the seed agents
from synapse.studio.api import errors, staff
from synapse.studio.audit import StudioAudit
from synapse.studio.ops import Studio
from synapse.studio.service import make_validators, tls_policy
from synapse.studio.store import Store
from test_studio_api_foundation import Chain, Peer
from registry_fixture import _tightened_risk_table  # noqa: F401 (autouse fixture)


NOW = 10_000.0
B = R.BASE + "/blocks"
GUARD = {"name": "g_one", "title": "Strict bank", "screen": "strict", "verdict_gate": "all_actions",
         "extra_masks": ["email", "sort_code"], "blocked_topics": ["investment_advice"], "refusal": "out_of_scope_cards",
         "max_reply_sentences": 2, "escalate_on": ["caller_asks_for_person"],
         "knowledge": {"citations": "required", "max_passages": 3}}
LIFECYCLE = [r for r in R.ROUTES if r.handler.startswith("lc_")]


class Env:
    def __init__(self, tmp_path, staff_ctx=None):
        self.store, self.chain, self.decisions = Store(tmp_path / "s.db"), Chain(), Chain()
        self.s = Studio(self.store, StudioAudit(self.chain), make_validators(self.store),
                        seeded_activeset, clock=lambda: NOW)
        decider = R.studio_decider(self.decisions, wall=lambda: datetime.fromtimestamp(NOW, timezone.utc))
        app = R.build_app(self.s, staff_ctx or staff.TestStaff(), decider=decider, ports={80: "internal"})
        self.http = TestClient(Peer(app), raise_server_exceptions=False)

    def call(self, method, path, *, user="adm-0102", role="admin", stepup=NOW - 10, peer="staff-gateway", headers=None, **kw):
        h = {"x-peer": peer} if peer else {}
        if user is not None:
            h["x-test-staff"] = f"{user};{role};{'' if stepup is None else stepup}"
        return self.http.request(method, path, headers={**h, **(headers or {})}, **kw)

    def draft(self, kind="guardrail", name="g_one", body=GUARD, **kw):
        return self.call("PUT", f"{B}/{kind}/{name}/draft", json={"body": body}, headers={"if-none-match": "*"}, **kw)

    def publish(self, kind="guardrail", name="g_one", **kw):
        rev = self.store.get_draft(kind, name).rev
        return self.call("POST", f"{B}/{kind}/{name}/publish", headers={"if-match": f'"{rev}"'}, **kw)

    def vpath(self, v, kind="guardrail", name="g_one"):
        return f"{B}/{kind}/{name}/versions/{v}"

    def sha(self, v, kind="guardrail", name="g_one"):
        return self.store.get_version(kind, name, v).sha256

    def gate(self, v, kind="guardrail", name="g_one", **kw):
        return self.call("POST", self.vpath(v, kind, name) + "/gate", json={"confirm": True}, **kw)

    def promote(self, v, env, kind="guardrail", name="g_one", **kw):
        return self.call("POST", self.vpath(v, kind, name) + f"/promote/{env}",
                         headers={"if-match": f'"{self.sha(v, kind, name)}"'}, **kw)

    def live(self, kind="guardrail", name="g_one", body=GUARD):
        assert self.draft(kind, name, body).status_code == 201
        v = self.publish(kind, name).json()["version"]
        for r in (self.gate(v, kind, name), self.promote(v, "test", kind, name)):
            assert r.status_code == 200, r.text
        r = self.promote(v, "live", kind, name)
        assert r.status_code == 200, r.text
        return v


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    e = Env(tmp_path)
    yield e
    e.store.close()


def shaped(r, status, code=None):
    assert r.status_code == status, r.text
    e = r.json()["error"]
    assert set(e) >= {"code", "message", "issues", "request_id"} and re.fullmatch("[0-9a-f]{32}", e["request_id"])
    assert e["message"] == errors.MESSAGES[e["code"]] and (code is None or e["code"] == code)
    return e


def concrete(path):
    return (path.replace("{kind}", "guardrail").replace("{name}", "g_one").replace("{v}", "v001"))



def test_every_lifecycle_route_is_a_staff_route_from_the_gateway_only():
    pol = tls_policy()
    assert len(LIFECYCLE) == 27
    for r in LIFECYCLE:
        assert r.principal == "staff" and pol[f"{r.method} {r.path}"] == frozenset({"staff-gateway"})


def test_idempotent_routes():
    assert {r.handler for r in LIFECYCLE if r.idempotent} == {"lc_publish", "lc_promote_live", "lc_rollback"}


@pytest.mark.parametrize("route", LIFECYCLE, ids=lambda r: f"{r.method} {r.path}")
def test_no_staff_is_401(env, route):
    shaped(env.call(route.method, concrete(route.path), user=None), 401, "no_staff")


@pytest.mark.parametrize("peer", ["studio-assistant", "owner-cli", "studio-runner"])
@pytest.mark.parametrize("route", LIFECYCLE, ids=lambda r: f"{r.method} {r.path}")
def test_machine_identities_are_refused_on_every_staff_route(env, route, peer):
    shaped(env.call(route.method, concrete(route.path), peer=peer), 401, "no_staff")



READ = {"admin", "studio_designer", "supervisor", "auditor", "operator", "engineer"}
ALLOWED = {"studio.read": READ, "studio.draft": {"admin", "studio_designer"}, "studio.submit": {"admin", "studio_designer"},
           "studio.activate": {"admin", "studio_designer"}, "studio.impact_seen": {"admin", "studio_designer"}, "studio.approve": {"admin"}, "studio.reject": {"admin", "studio_designer", "supervisor"}, "studio.rollback": {"admin", "studio_designer"}, "studio.retire": {"admin"},
           "studio.disable": {"admin", "supervisor"}, "studio.kill_switch": {"admin"}}
ROLES = ("admin", "studio_designer", "supervisor", "auditor", "operator", "engineer", "knowledge_reviewer", "agent")
DENIED = [(r, role) for r in LIFECYCLE for role in ROLES if role not in ALLOWED[r.action]]


BODIES = {"lc_draft_put": {"body": GUARD}, "lc_gate_run": {"confirm": True}, "lc_rollback": {"to": "v001"},
          "lc_reject": {"reason_code": "manual"}, "lc_retire": {"reason_code": "manual"}, "lc_disable": {"reason_code": "manual"},
          "lc_kill_put": {"on": True, "reason_code": "manual"}, "lc_promote_canary": {"share": 10}}


@pytest.mark.parametrize("route,role", DENIED, ids=[f"{r.method} {r.path} {role}" for r, role in DENIED])
def test_each_role_is_refused_what_it_may_not_do(env, route, role):
    e = shaped(env.call(route.method, concrete(route.path), role=role, user="adm-0108", json=BODIES.get(route.handler)), 403, "forbidden")
    assert e["reason"] == "role not allowed"


def test_the_designer_works_on_their_own_draft_only(env):
    assert env.draft(user="adm-0108", role="studio_designer").status_code == 201
    other = env.call("PUT", f"{B}/guardrail/g_one/draft", json={"body": GUARD}, headers={"if-match": '"1"'},
                     user="adm-0105", role="studio_designer")
    assert shaped(other, 403)["reason"] == "not your draft"
    assert env.publish(user="adm-0105", role="studio_designer").status_code == 403
    assert env.publish(user="adm-0108", role="studio_designer").status_code == 201
    assert env.gate("v001", user="adm-0105", role="studio_designer").status_code == 403
    assert env.gate("v001", user="adm-0108", role="studio_designer").status_code == 200
    assert env.promote("v001", "test", user="adm-0108", role="studio_designer").status_code == 200
    assert env.promote("v001", "live", user="adm-0108", role="studio_designer").status_code == 200


def test_the_supervisor_may_disable_only(env):
    v = env.live()
    for method, path, body in (("POST", env.vpath(v) + "/retire", BODIES["lc_retire"]),
                               ("POST", B + "/guardrail/g_one/rollback", BODIES["lc_rollback"]),
                               ("PUT", R.BASE + "/kill-switch", BODIES["lc_kill_put"])):
        assert env.call(method, path, json=body, role="supervisor", headers={"if-match": env.sha(v)}).status_code == 403
    r = env.call("POST", env.vpath(v) + "/disable", json={"reason_code": "incident"}, role="supervisor",
                 headers={"if-match": env.sha(v)})
    assert r.status_code == 200 and r.json()["disabled"] is True


def test_builtin_names_cannot_be_drafted(env):
    for kind, name in (("tool", "list_cards"),):
        r = env.call("PUT", f"{B}/{kind}/{name}/draft", json={"body": {}}, headers={"if-none-match": "*"})
        assert shaped(r, 403)["reason"] == "not a built-in edit"



STEPUP = [("POST", "/versions/v001/promote/live", None), ("POST", "/rollback", {"to": "v001"}),
          ("POST", "/versions/v001/retire", {"reason_code": "manual"}), ("POST", "/versions/v001/disable", {"reason_code": "manual"}),
          ("PUT", "kill", {"on": True, "reason_code": "incident"})]


@pytest.mark.parametrize("stepup", [None, NOW - 301, NOW + 60])
@pytest.mark.parametrize("method,tail,body", STEPUP)
def test_step_up_missing_or_old_is_refused_and_changes_nothing(env, method, tail, body, stepup):
    v = env.live()
    path = R.BASE + "/kill-switch" if tail == "kill" else B + "/guardrail/g_one" + tail
    r = env.call(method, path, json=body, stepup=stepup, headers={"if-match": env.sha(v)})
    assert shaped(r, 403)["reason"] == "step-up required"
    assert env.store.active_version("guardrail", "g_one").disabled is False and env.store.meta_get("kill_switch") is None
    assert len(env.store.list_versions("guardrail", "g_one", after=None, limit=10).items) == 1



def test_unknown_names_are_404_for_a_reader_and_403_for_anyone_else(env):
    for path in (f"{B}/guardrail/nope", f"{B}/nokind/nope", f"{B}/guardrail/NOPE/versions", f"{B}/guardrail/g_one/versions/v1",
                 f"{B}/guardrail/nope/history", f"{B}/agent/nope/impact"):
        shaped(env.call("GET", path, role="auditor"), 404, "not_found")
        shaped(env.call("GET", path, role="agent"), 403, "forbidden")


def test_unknown_version_on_a_write_route_is_404_for_an_admin(env):
    env.live()
    shaped(env.gate("v009"), 404, "not_found")
    r = env.call("POST", env.vpath("v009") + "/promote/live", headers={"if-match": "0" * 64})
    shaped(r, 404, "not_found")



def test_draft_needs_if_none_match_to_create_and_if_match_to_change(env):
    shaped(env.call("PUT", f"{B}/guardrail/g_one/draft", json={"body": GUARD}), 428, "precondition_required")
    r = env.draft()
    assert r.status_code == 201 and r.headers["etag"] == '"1"' and r.json()["rev"] == 1
    assert shaped(env.draft(), 412, "stale_revision")["current_rev"] == 1
    put = lambda rev: env.call("PUT", f"{B}/guardrail/g_one/draft", json={"body": {**GUARD, "title": "two"}},  # noqa: E731
                               headers={"if-match": f'"{rev}"'})
    assert shaped(put(7), 412, "stale_revision")["current_rev"] == 1
    assert put(1).status_code == 200
    g = env.call("GET", f"{B}/guardrail/g_one/draft", role="auditor")
    assert g.headers["etag"] == '"2"' and g.json()["body"]["title"] == "two"


@pytest.mark.parametrize("body", [{"body": GUARD, "rev": 3}, {"body": GUARD, "state": "active"}, {"draft": GUARD},
                                  {"body": "text"}, {"body": {**GUARD, "name": "x" * 200}}])
def test_draft_body_is_strict_and_never_echoed(env, body):
    r = env.call("PUT", f"{B}/guardrail/g_one/draft", json=body, headers={"if-none-match": "*"})
    shaped(r, 422, "bad_request")
    assert "x" * 41 not in r.text and env.store.get_draft("guardrail", "g_one") is None


def test_publish_needs_the_current_rev(env):
    env.draft()
    shaped(env.call("POST", f"{B}/guardrail/g_one/publish"), 428)
    assert shaped(env.call("POST", f"{B}/guardrail/g_one/publish", headers={"if-match": '"9"'}), 412,
                  "stale_revision")["current_rev"] == 1
    assert env.store.list_versions("guardrail", "g_one", after=None, limit=10).items == ()


def test_publish_of_an_invalid_draft_is_400_with_issues_and_no_version(env):
    env.draft(body={**GUARD, "screen": "lax"})
    e = shaped(env.publish(), 400, "validation_failed")
    assert e["issues"] and env.store.list_versions("guardrail", "g_one", after=None, limit=10).items == ()
    t = env.call("POST", f"{B}/guardrail/g_one/draft/test")
    assert t.status_code == 200 and t.json()["ok"] is False and t.json()["issues"]


@pytest.mark.parametrize("body", [{}, {"confirm": False}, {"confirm": 1}, {"confirm": "true"}, {"confirm": True, "x": 1}])
def test_gate_needs_confirm_strictly_true(env, body):
    env.draft()
    env.publish()
    shaped(env.call("POST", env.vpath("v001") + "/gate", json=body), 422, "bad_request")
    assert env.store.get_gate("guardrail", "g_one", "v001") is None


def test_promotion_needs_the_version_sha(env):
    env.draft()
    env.publish()
    env.gate("v001")
    shaped(env.call("POST", env.vpath("v001") + "/promote/test"), 428)
    shaped(env.call("POST", env.vpath("v001") + "/promote/test", headers={"if-match": "0" * 64}), 412, "stale_hash")
    shaped(env.call("POST", env.vpath("v001") + "/promote/test", headers={"if-match": "nope"}), 422)
    assert env.store.test_pointer("guardrail", "g_one") is None


def test_live_before_test_is_a_state_conflict_naming_the_refusal(env):
    env.draft()
    env.publish()
    env.gate("v001")
    e = shaped(env.promote("v001", "live"), 409, "state_conflict")
    assert e["refusal"] == "not_in_test"
    assert env.store.get_version("guardrail", "g_one", "v001").state == "candidate"


def test_promote_without_a_gate_is_gate_missing(env):
    env.draft()
    env.publish()
    assert shaped(env.promote("v001", "test"), 409)["refusal"] == "gate_missing"


def test_retire_and_disable_need_a_listed_reason_code(env):
    v = env.live()
    r = env.call("POST", env.vpath(v) + "/disable", json={"reason_code": "because"}, headers={"if-match": env.sha(v)})
    assert shaped(r, 403)["reason"] == "reason code not allowed"
    shaped(env.call("POST", env.vpath(v) + "/retire", json={"reason_code": "manual"}), 428)



def test_audit_down_is_503_and_nothing_changes(env):
    v = env.live()
    env.chain.fail = True
    for r in (env.call("PUT", f"{B}/guardrail/g_one/draft", json={"body": {**GUARD, "title": "x"}}, headers={"if-match": '"1"'}),
              env.publish(), env.call("POST", env.vpath(v) + "/disable", json={"reason_code": "incident"},
                                      headers={"if-match": env.sha(v)}),
              env.call("PUT", R.BASE + "/kill-switch", json={"on": True, "reason_code": "incident"}),
              env.call("POST", f"{B}/guardrail/g_one/rollback", json={"to": v})):
        shaped(r, 503, "studio_unavailable")
    assert env.store.get_draft("guardrail", "g_one").rev == 1 and env.store.meta_get("kill_switch") is None
    assert env.store.active_version("guardrail", "g_one").disabled is False
    assert len(env.store.list_versions("guardrail", "g_one", after=None, limit=10).items) == 1


def _candidate_in(env, stage):
    """g_one v001 published; gated when stage >= 1, in test when stage >= 2, live when stage >= 3."""
    env.draft()
    env.publish()
    for step in (lambda: env.gate("v001"), lambda: env.promote("v001", "test"), lambda: env.promote("v001", "live"))[:stage]:
        assert step().status_code == 200
    return env.store.get_version("guardrail", "g_one", "v001")


@pytest.mark.parametrize("stage,step", [
    (0, lambda e: e.gate("v001")),
    (1, lambda e: e.promote("v001", "test")),
    (2, lambda e: e.promote("v001", "live")),
    (3, lambda e: e.call("POST", e.vpath("v001") + "/retire", json={"reason_code": "manual"}, headers={"if-match": e.sha("v001")})),
], ids=["gate", "promote_test", "promote_live", "retire"])
def test_audit_down_on_a_step_that_would_succeed_is_503_and_changes_nothing(env, stage, step):
    before = _candidate_in(env, stage)
    gate, pointer = env.store.get_gate("guardrail", "g_one", "v001"), env.store.test_pointer("guardrail", "g_one")
    env.chain.fail = True
    shaped(step(env), 503, "studio_unavailable")
    assert env.store.get_version("guardrail", "g_one", "v001") == before
    assert env.store.get_gate("guardrail", "g_one", "v001") == gate and env.store.test_pointer("guardrail", "g_one") == pointer


@pytest.mark.parametrize("stage,tail,body", [(2, "/promote/live", None), (3, "/retire", {"reason_code": "manual"}),
                                             (3, "/disable", {"reason_code": "manual"})])
def test_another_sha_is_stale_hash_and_changes_nothing(env, stage, tail, body):
    before = _candidate_in(env, stage)
    shaped(env.call("POST", env.vpath("v001") + tail, json=body, headers={"if-match": "0" * 64}), 412, "stale_hash")
    assert env.store.get_version("guardrail", "g_one", "v001") == before


def test_retire_over_http_writes_attempt_and_outcome(env):
    _candidate_in(env, 3)
    r = env.call("POST", env.vpath("v001") + "/retire", json={"reason_code": "manual"}, headers={"if-match": env.sha("v001")})
    assert r.status_code == 200 and r.json()["state"] == "retired"
    assert [(e.action, e.kind, e.decision) for e in env.chain.rows[-2:]] == [
        ("studio.retire", "attempt", "allow"), ("studio.retire", "outcome", "ok")]


def test_a_retired_version_is_no_longer_reported_in_test(env):
    """It stayed "Test v1" with every action that could clear it greyed out."""
    _candidate_in(env, 3)
    assert env.call("GET", f"{B}/guardrail/g_one").json()["test"]["version"] == "v001"
    env.call("POST", env.vpath("v001") + "/retire", json={"reason_code": "manual"}, headers={"if-match": env.sha("v001")})
    assert env.call("GET", f"{B}/guardrail/g_one").json()["test"] is None


def test_the_impact_read_unlocks_an_agent_promotion_and_is_audited(env):
    v = env.store.add_version("agent", "a_one", {"x": 1}, parent=None, locks=None, compiled_sha256=None, actor="adm-0102",
                              editors=("adm-0102",))
    a = seeded_activeset()
    report = {"catalogue_sha256": a.catalogue_sha256, "floor_sha256": a.floor_sha256, "packs_sha256": a.packs_sha256}
    env.store.put_gate("agent", "a_one", "v001", status="passed", version_sha=v.sha256, report_sha="a" * 64, report=report,
                       **report)
    env.store.set_test_pointer("agent", "a_one", "v001", v.sha256, actor="adm-0102")
    live = lambda: env.promote("v001", "live", "agent", "a_one")  # noqa: E731
    assert shaped(live(), 409)["refusal"] == "shared_impact_unseen"
    env.chain.fail = True
    shaped(env.call("GET", f"{B}/agent/a_one/impact?version=v001"), 503)
    assert env.store.impact_seen("agent", "a_one", "v001") == frozenset()
    env.chain.fail = False
    assert env.call("GET", f"{B}/agent/a_one/impact?version=v001").status_code == 200
    assert [(e.action, e.kind) for e in env.chain.rows[-2:]] == [("studio.impact_seen", "attempt"), ("studio.impact_seen", "outcome")]
    assert shaped(live(), 409)["refusal"] == "revalidate"


def test_a_refusal_writes_an_error_outcome_row(env):
    env.draft()
    env.publish()
    env.promote("v001", "test")
    assert [(e.action, e.kind, e.decision) for e in env.chain.rows[-2:]] == [
        ("studio.promote_test", "attempt", "allow"), ("studio.promote_test", "outcome", "error")]



def test_list_and_summary_show_draft_test_live_and_gate(env):
    env.live()
    env.draft("flow", "f_one", example_data())
    r = env.call("GET", B, role="auditor")
    assert r.status_code == 200
    rows = {(x["kind"], x["name"]): x for x in r.json()["items"]}
    g = rows[("guardrail", "g_one")]
    sha = env.sha("v001")
    assert g["draft_rev"] == 1 and g["latest"]["version"] == "v001" and g["gate"] == "passed"
    assert g["test"] == {"version": "v001", "sha256": sha}
    assert g["live"] == {"version": "v001", "sha256": sha, "disabled": False, "regate": False}
    assert rows[("flow", "f_one")]["latest"] is None and rows[("flow", "f_one")]["live"] is None
    one = env.call("GET", B + "?limit=1").json()
    assert len(one["items"]) == 1 and one["next"]
    d = env.call("GET", f"{B}/guardrail/g_one", role="operator").json()
    assert d["draft"]["rev"] == 1 and [x["version"] for x in d["versions"]["items"]] == ["v001"]
    v = env.call("GET", env.vpath("v001"), role="engineer").json()
    assert v["body"] == GUARD and v["sha256"] == sha and v["state"] == "active"
    assert env.call("GET", env.vpath("v001") + "/gate").json()["report"]["model_eval"] == "not_run"


def test_list_filters_by_kind_before_paging(env):
    env.live()
    env.draft("flow", "f_one", example_data())
    env.draft("flow", "f_two", example_data())
    only = env.call("GET", B + "?kind=flow&limit=1").json()
    assert [(x["kind"], x["name"]) for x in only["items"]] == [("flow", "f_one")] and only["next"]
    rest = env.call("GET", B + "?kind=flow&limit=1&after=" + only["next"]).json()
    assert [x["name"] for x in rest["items"]] == ["f_two"] and rest["next"] is None
    assert env.call("GET", B + "?kind=nope").status_code == 422


def test_diff_and_risk_come_from_code(env):
    env.live()
    loose = {**GUARD, "max_reply_sentences": 5}
    env.call("PUT", f"{B}/guardrail/g_one/draft", json={"body": loose}, headers={"if-match": '"1"'})
    d = env.call("GET", f"{B}/guardrail/g_one/diff?from=v001&to=draft").json()
    assert d["risk"] == "R1" and d["risk_raising"] is True
    assert [(c["path"], c["before"], c["after"]) for c in d["changes"]] == [(["max_reply_sentences"], 2, 5)]
    shaped(env.call("GET", f"{B}/guardrail/g_one/diff?from=v001&to=v002"), 404)
    shaped(env.call("GET", f"{B}/guardrail/g_one/diff?from=1&to=draft"), 422)


def test_impact_lists_the_flows_that_lock_an_agent_and_records_the_admin_read(env):
    a = env.store.add_version("agent", "a_one", {"x": 1}, parent=None, locks=None, compiled_sha256=None, actor="adm-0102",
                              editors=("adm-0102",))
    env.store.set_state("agent", "a_one", "v001", "active", None)
    f = env.store.add_version("flow", "f_one", {}, parent=None, compiled_sha256=None, actor="adm-0102",
                              locks={"agent:a_one": {"version": "v001", "sha256": a.sha256}})
    env.store.set_state("flow", "f_one", f.version, "active", None)
    r = env.call("GET", f"{B}/agent/a_one/impact?version=v001", role="auditor")
    assert r.json()["flows"] == [{"name": "f_one", "version": "v001", "state": "active"}]
    assert env.store.impact_seen("agent", "a_one", "v001") == frozenset()
    env.call("GET", f"{B}/agent/a_one/impact?version=v001")
    assert env.store.impact_seen("agent", "a_one", "v001") == {"adm-0102"}
    shaped(env.call("GET", f"{B}/agent/a_one/impact?version=v009"), 404)


def test_a_designer_who_may_activate_has_their_impact_read_recorded(env):
    """A flow designer may take an agent live, so their read counts; an auditor, who may not, leaves no record."""
    env.store.add_version("agent", "a_one", {"x": 1}, parent=None, locks=None, compiled_sha256=None, actor="adm-0102", editors=("adm-0102",))
    env.call("GET", f"{B}/agent/a_one/impact?version=v001", user="adm-0108", role="studio_designer")
    assert env.store.impact_seen("agent", "a_one", "v001") == {"adm-0108"}


def test_impact_seen_is_an_explicit_post_the_policy_gates_by_role(env):
    env.store.add_version("agent", "a_one", {"x": 1}, parent=None, locks=None, compiled_sha256=None, actor="adm-0102", editors=("adm-0102",))
    url = f"{B}/agent/a_one/impact-seen?version=v001"
    shaped(env.call("POST", url, role="auditor"), 403)
    assert env.store.impact_seen("agent", "a_one", "v001") == frozenset()
    shaped(env.call("POST", f"{B}/agent/a_one/impact-seen?version=v009"), 404)
    shaped(env.call("POST", f"{B}/agent/a_one/impact-seen"), 404)
    env.chain.fail = True
    shaped(env.call("POST", url), 503)
    env.chain.fail = False
    assert env.store.impact_seen("agent", "a_one", "v001") == frozenset()
    assert env.call("POST", url).json() == {"agent": "a_one", "version": "v001", "seen": True}
    assert env.store.impact_seen("agent", "a_one", "v001") == {"adm-0102"}
    assert [(e.action, e.kind) for e in env.chain.rows[-2:]] == [("studio.impact_seen", "attempt"), ("studio.impact_seen", "outcome")]


def test_kill_switch_reads_and_turns(env):
    assert env.call("GET", R.BASE + "/kill-switch", role="auditor").json() == {"on": False, "reason_code": None}
    assert env.call("PUT", R.BASE + "/kill-switch", json={"on": True, "reason_code": "incident"}).status_code == 200
    assert env.call("GET", R.BASE + "/kill-switch").json() == {"on": True, "reason_code": "incident"}
    shaped(env.call("PUT", R.BASE + "/kill-switch", json={"on": "yes", "reason_code": "incident"}), 422)



def test_one_admin_does_the_whole_lifecycle_over_http(env):
    ops = lambda: [e.action for e in env.chain.rows if e.kind == "outcome" and e.decision == "ok"]  # noqa: E731
    assert env.draft().status_code == 201
    t = env.call("POST", f"{B}/guardrail/g_one/draft/test")
    assert t.status_code == 200 and t.json() == {"ok": True, "issues": [], "rev": 1}
    p = env.publish()
    assert p.status_code == 201 and p.json()["version"] == "v001" and p.json()["state"] == "candidate"
    g = env.gate("v001")
    assert g.status_code == 200 and g.json()["status"] == "passed"
    assert {c["id"] for c in g.json()["report"]["checks"]} == {"validate", "locks", "supersede"}
    assert env.promote("v001", "test").json()["test"]["version"] == "v001"
    live = env.promote("v001", "live")
    assert live.status_code == 200 and live.json()["state"] == "active"
    hist = env.call("GET", f"{B}/guardrail/g_one/history").json()["items"]
    assert [(h["version"], h["op"], h["actor"]) for h in hist] == [
        ("v001", "submit", "adm-0102"), ("v001", "gate", "adm-0102"), ("v001", "promote_test", "adm-0102"), ("v001", "activate", "adm-0102")]
    assert all({"seq", "from", "to", "reason", "at"} <= h.keys() for h in hist)

    env.call("PUT", f"{B}/guardrail/g_one/draft", json={"body": {**GUARD, "title": "two"}}, headers={"if-match": '"1"'})
    assert env.publish().json()["version"] == "v002"
    d = env.call("GET", f"{B}/guardrail/g_one/diff?from=v001&to=v002").json()
    assert [c["path"] for c in d["changes"]] == [["title"]] and d["risk"] == "R0"
    rb = env.call("POST", f"{B}/guardrail/g_one/rollback", json={"to": "v001"})
    assert rb.status_code == 201 and rb.json()["version"] == "v003" and rb.json()["state"] == "candidate"
    assert env.gate("v003").json()["status"] == "passed"
    assert env.promote("v003", "test").status_code == 200
    assert env.promote("v003", "live").json()["state"] == "active"
    assert env.store.get_version("guardrail", "g_one", "v001").state == "retired"
    # v003 has the body of v001, which went live and was replaced: the console does not hold its release (missed targets)
    assert env.call("GET", env.vpath("v003")).json()["rollback"] is True
    assert env.call("GET", env.vpath("v002")).json()["rollback"] is False
    dis = env.call("POST", env.vpath("v003") + "/disable", json={"reason_code": "incident"}, headers={"if-match": env.sha("v003")})
    assert dis.status_code == 200 and dis.json()["disabled"] is True
    for on in (True, False):
        assert env.call("PUT", R.BASE + "/kill-switch", json={"on": on, "reason_code": "incident"}).json()["on"] is on

    hist = env.call("GET", f"{B}/guardrail/g_one/history?limit=100").json()["items"]
    assert [(h["version"], h["op"]) for h in hist][4:] == [
        ("v002", "submit"), ("v003", "rollback"), ("v003", "gate"), ("v003", "promote_test"), ("v001", "supersede"),
        ("v003", "activate"), ("v003", "disable")]
    assert {h["actor"] for h in hist} == {"adm-0102"} and hist[5]["reason"] == "rollback from v001"
    assert ops() == ["studio.draft_save", "studio.submit", "studio.gate", "studio.promote_test", "studio.activate",
                     "studio.draft_save", "studio.submit", "studio.rollback", "studio.gate", "studio.promote_test",
                     "studio.activate", "studio.disable", "studio.kill_switch", "studio.kill_switch"]
    rows = env.chain.rows
    assert [e.kind for e in rows] == ["attempt", "outcome"] * (len(rows) // 2)
    decided = [(e.action, e.kind) for e in env.decisions.rows if e.kind in ("attempt", "outcome")]
    assert ("studio.activate", "outcome") in decided and ("studio.rollback", "outcome") in decided


@pytest.fixture
def seeded_env(tmp_path, monkeypatch):
    """Env on a studio the seed released into: a flow that names the seed agents locks them."""
    from seeded import seeded_db
    from synapse.studio import bundle
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    seeded_db(tmp_path / "s.db")
    e = Env(tmp_path)
    e.s.activeset = lambda: bundle.store_activeset(e.store)
    yield e
    e.store.close()


def test_a_flow_is_drafted_tested_with_a_walk_and_gated_over_http(seeded_env):
    env = seeded_env
    assert env.draft("flow", "f_one", example_data()).status_code == 201
    t = env.call("POST", f"{B}/flow/f_one/draft/test").json()
    assert t["ok"] is True and t["walk"]["edges"] == t["walk"]["edges_covered"] > 0
    assert env.publish("flow", "f_one").status_code == 201
    g = env.gate("v001", "flow", "f_one").json()
    assert g["status"] == "passed" and {c["id"] for c in g["report"]["checks"]} == {"validate", "walk", "locks"}


def test_publish_is_idempotent_with_a_key(env):
    env.draft()
    k = {"idempotency-key": "3f1d2c4b-0000-4000-8000-000000000001", "if-match": '"1"'}
    a = env.call("POST", f"{B}/guardrail/g_one/publish", headers=k)
    b = env.call("POST", f"{B}/guardrail/g_one/publish", headers=k)
    assert a.json() == b.json() and b.headers.get("idempotent-replay") == "true"
    assert len(env.store.list_versions("guardrail", "g_one", after=None, limit=10).items) == 1


def test_a_duplicate_sent_while_the_first_still_runs_publishes_nothing(env, monkeypatch):
    env.draft()
    k = {"idempotency-key": "3f1d2c4b-0000-4000-8000-000000000002", "if-match": '"1"'}
    inside, release, real = threading.Event(), threading.Event(), env.s.submit

    def held(*a, **kw):
        inside.set()
        release.wait(10)
        return real(*a, **kw)
    monkeypatch.setattr(env.s, "submit", held)
    first = []
    t = threading.Thread(target=lambda: first.append(env.call("POST", f"{B}/guardrail/g_one/publish", headers=k)))
    t.start()
    assert inside.wait(10)
    dup = env.call("POST", f"{B}/guardrail/g_one/publish", headers=k)
    release.set()
    t.join(10)
    shaped(dup, 409, "state_conflict")
    assert first[0].status_code == 201
    assert len(env.store.list_versions("guardrail", "g_one", after=None, limit=10).items) == 1
    replay = env.call("POST", f"{B}/guardrail/g_one/publish", headers=k)
    assert replay.json() == first[0].json() and replay.headers.get("idempotent-replay") == "true"


def test_a_publish_that_fails_frees_its_key(env, monkeypatch):
    env.draft()
    k = {"idempotency-key": "3f1d2c4b-0000-4000-8000-000000000003", "if-match": '"1"'}
    real = env.s.submit
    monkeypatch.setattr(env.s, "submit", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert env.call("POST", f"{B}/guardrail/g_one/publish", headers=k).status_code == 500
    monkeypatch.setattr(env.s, "submit", real)
    assert env.call("POST", f"{B}/guardrail/g_one/publish", headers=k).status_code == 201



def test_gateway_staff_header_with_a_step_up_time_promotes_live(tmp_path):
    e = Env(tmp_path, staff.GatewayStaff())

    def call(method, path, stepup, **kw):
        h = {"x-peer": "staff-gateway", "x-synapse-staff": f"adm-0102;admin;{stepup}", **kw.pop("headers", {})}
        return e.http.request(method, path, headers=h, **kw)

    assert call("PUT", f"{B}/guardrail/g_one/draft", "", json={"body": GUARD}, headers={"if-none-match": "*"}).status_code == 201
    assert call("POST", f"{B}/guardrail/g_one/publish", "", headers={"if-match": '"1"'}).status_code == 201
    assert call("POST", e.vpath("v001") + "/gate", "", json={"confirm": True}).status_code == 200
    sha = {"if-match": e.sha("v001")}
    assert call("POST", e.vpath("v001") + "/promote/test", "", headers=sha).status_code == 200
    assert shaped(call("POST", e.vpath("v001") + "/promote/live", "", headers=sha), 403)["reason"] == "step-up required"
    assert call("POST", e.vpath("v001") + "/promote/live", str(NOW - 30), headers=sha).status_code == 200
    assert call("GET", B, "", headers={"x-test-staff": "adm-0102;admin;"}).status_code == 200
    r = e.http.get(B, headers={"x-peer": "staff-gateway", "x-test-staff": f"adm-0102;admin;{NOW}"})
    assert r.status_code == 401
    e.store.close()



def test_the_author_alone_takes_a_loosened_guardrail_live_and_may_record_an_approval(env):
    env.live()
    loose = GUARD | {"screen": "standard"}
    rev = env.store.get_draft("guardrail", "g_one").rev
    assert env.call("PUT", f"{B}/guardrail/g_one/draft", json={"body": loose}, headers={"if-match": f'"{rev}"'}).status_code == 200
    v = env.publish().json()["version"]
    for r in (env.gate(v), env.promote(v, "test")):
        assert r.status_code == 200, r.text
    cand = next(x for x in env.call("GET", f"{B}/guardrail/g_one").json()["versions"]["items"] if x["version"] == v)
    assert "approval" not in cand

    def approve(user="adm-0102", sha=None, **kw):
        return env.call("POST", env.vpath(v) + "/approve", user=user, headers={"if-match": f'"{sha or env.sha(v)}"'}, **kw)
    assert shaped(approve(stepup=None), 403)["reason"] == "step-up required"
    shaped(approve(sha="0" * 64), 412, "stale_hash")
    shaped(approve(role="studio_designer"), 403)
    assert approve().status_code == 200 and [a.approver for a in env.store.approvals("guardrail", "g_one", v)] == ["adm-0102"]
    assert env.promote(v, "live").status_code == 200
    assert env.store.active_version("guardrail", "g_one").version == v


def test_a_designer_discards_a_candidate_with_a_step_up_a_code_and_a_masked_note(env):
    env.live()
    rev = env.store.get_draft("guardrail", "g_one").rev
    loose = GUARD | {"screen": "standard"}
    assert env.call("PUT", f"{B}/guardrail/g_one/draft", json={"body": loose}, headers={"if-match": f'"{rev}"'}).status_code == 200
    v = env.publish().json()["version"]
    for r in (env.gate(v), env.promote(v, "test")):
        assert r.status_code == 200, r.text

    def reject(user="adm-0109", sha=None, body=None, **kw):
        return env.call("POST", env.vpath(v) + "/reject", user=user, headers={"if-match": f'"{sha or env.sha(v)}"'},
                        json=body or {"reason_code": "wording", "note": "too loose 4111 1111 1111 1111"}, **kw)
    assert shaped(reject(stepup=None), 403)["reason"] == "step-up required"
    shaped(reject(sha="0" * 64), 412, "stale_hash")
    assert shaped(reject(body={"reason_code": "free_text_x"}), 403)["reason"] == "reason code not allowed"
    shaped(reject(role="agent"), 403)
    assert env.store.get_version("guardrail", "g_one", v).state == "candidate"
    r = reject()
    assert r.status_code == 200 and r.json()["state"] == "rejected"
    t = [t for t in env.store.transitions("guardrail", "g_one") if t.op == "reject"][-1]
    assert t.actor == "adm-0109" and t.reason.startswith("wording: too loose") and "4111" not in t.reason
    outcome = env.chain.rows[-1]
    assert (outcome.action, outcome.kind, outcome.decision, outcome.subject.user, outcome.subject.role) == (
        "studio.reject", "outcome", "ok", "adm-0109", "admin")
    shaped(reject(), 409)


def _discard(env, rev, kind="guardrail", name="g_one", **kw):
    return env.call("DELETE", f"{B}/{kind}/{name}/draft", headers={"if-match": f'"{rev}"'}, **kw)


def test_discard_removes_an_unpublished_draft_and_audits_it(env):
    assert env.draft().status_code == 201
    r = _discard(env, 1)
    assert r.status_code == 200 and r.json()["discarded"] is True
    assert env.store.get_draft("guardrail", "g_one") is None and env.store.latest_version("guardrail", "g_one") is None
    assert [(e.action, e.kind) for e in env.chain.rows[-2:]] == [("studio.draft_discard", "attempt"), ("studio.draft_discard", "outcome")]
    shaped(_discard(env, 1), 404, "not_found")


def test_discard_needs_the_current_rev_and_the_draft_permission(env):
    env.draft()
    shaped(env.call("DELETE", f"{B}/guardrail/g_one/draft"), 428, "precondition_required")
    shaped(_discard(env, 7), 412, "stale_revision")
    shaped(_discard(env, 1, role="supervisor", user="adm-0108"), 403, "forbidden")
    assert env.store.get_draft("guardrail", "g_one") is not None


def test_discard_of_a_released_objects_draft_keeps_its_versions(env):
    env.live()
    d = env.store.get_draft("guardrail", "g_one")
    assert d is not None and _discard(env, d.rev).status_code == 200
    assert env.store.get_draft("guardrail", "g_one") is None and env.store.active_version("guardrail", "g_one") is not None


def test_discard_of_a_never_released_block_is_refused_while_an_active_agent_names_it(env):
    ghost = "g_ghost"
    assert env.draft("guardrail", ghost, {**GUARD, "name": ghost}).status_code == 201
    env.store.add_version("agent", "a_ref", {"guardrail": ghost}, parent=None, locks=None, compiled_sha256=None, actor="x", editors=("x",))
    env.store.set_state("agent", "a_ref", "v001", "active", None)
    e = shaped(_discard(env, 1, name=ghost), 409, "state_conflict")
    assert e["refusal"] == "in_use" and e["issues"][0]["path"] == "agent:a_ref"
    assert env.store.get_draft("guardrail", ghost) is not None


def test_discard_of_a_never_released_flow_is_refused_while_a_binding_names_it(env):
    assert env.draft("flow", "f_ghost", {"name": "f_ghost"}).status_code == 201
    env.store.add_version("binding", "line_a", {"line": "line_a", "flow": "f_ghost", "version": "v001"}, parent=None, locks=None,
                          compiled_sha256=None, actor="x", editors=("x",))
    env.store.set_state("binding", "line_a", "v001", "active", None)
    assert shaped(_discard(env, 1, kind="flow", name="f_ghost"), 409)["issues"][0]["path"] == "binding:line_a"
