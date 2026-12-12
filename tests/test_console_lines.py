"""Line routes: list, bind, stale binding, refusals, the adoption seam, audit and events."""
import json

import pytest

from console_fixtures import PW, Env, FakeCallState
from flow_registry_fixtures import ACTOR, CHANNEL, EXAMPLE_V2, add, clock
from synapse.console.calls_api import CallsConfig
from synapse.console.flows_api import AdoptResult
from synapse.flow import lines, store
from seeded import CATALOGUE

NAME = "lost_card_line"


def env_with_line(tmp_path, seed="two", on="v001", **cfg):
    env = Env(tmp_path, seed, **cfg)
    lines.bind("main", NAME, on, number="+442071234567", label="Main line", exposure="public", actor=ACTOR,
               channel=CHANNEL, approval=None, now=clock, root=env.root)
    return env


def pins(env):
    return {k: (v["flow"], v["version"]) for k, v in json.loads((env.root / "entrypoints.json").read_text())["lines"].items()}


def bind(c, to="v002", frm="v001", line="main", flow=NAME, expected_flow=NAME):
    return c.post(f"/api/lines/{line}/bind", headers=c.h,
                  json={"flow": flow, "version": to, "expected": {"flow": expected_flow, "version": frm}})


def code(r):
    return r.json()["error"]["code"]


def test_list_shape_and_can(tmp_path):
    env = env_with_line(tmp_path)
    r = env.sup.get("/api/lines")
    item = r.json()["items"][0]
    assert r.json()["next"] is None and set(item) == {"id", "label", "number", "flow", "version", "test_only", "bound_at", "by", "can"}
    assert (item["id"], item["label"], item["number"], item["flow"], item["version"], item["test_only"]) == (
        "main", "Main line", "+442071234567", NAME, "v001", False)
    assert item["can"] == [] and env.admin.get("/api/lines").json()["items"][0]["can"] == ["lines.bind"]
    assert item["by"] == ACTOR and item["bound_at"].endswith("Z")


def shadow_env(tmp_path, shadowed):
    fake = FakeCallState()
    fake.studio_shadowed = shadowed
    return env_with_line(tmp_path, calls=CallsConfig(client=fake)), fake


def test_shadowed_studio_lines_each_with_its_reason_and_the_line_callers_reach(tmp_path):
    env, _ = shadow_env(tmp_path, {"main": "line_id", "cards": "number (main)"})
    r = env.sup.get("/api/lines/shadowed")
    assert r.status_code == 200
    assert r.json() == {"items": [{"line": "cards", "reason": "number", "reaches": "main"},
                                  {"line": "main", "reason": "line_id", "reaches": "main"}]}
    assert env.admin.get("/api/lines/shadowed").status_code == 200


def test_no_shadowed_studio_lines_is_an_empty_list(tmp_path):
    env, _ = shadow_env(tmp_path, {})
    assert env.sup.get("/api/lines/shadowed").json() == {"items": []}


def test_shadowed_lines_need_lines_read_and_refusal_asks_call_state_nothing(tmp_path):
    env, fake = shadow_env(tmp_path, {"main": "line_id"})
    anon = env.session("alice")
    anon.cookies.clear()
    assert anon.get("/api/lines/shadowed").status_code == 401
    r = env.agent.get("/api/lines/shadowed")
    assert r.status_code == 403 and code(r) == "forbidden" and "main" not in r.text
    assert ("reload",) not in fake.requests


@pytest.mark.parametrize("broken", ["down", "unknown_reason", "bad_id", "older_call_state", "no_client"])
def test_shadowed_lines_never_read_as_none_when_call_state_cannot_say(tmp_path, broken):
    env, fake = shadow_env(tmp_path, {"main": "line_id"})
    if broken == "down":
        fake.down = True
    elif broken == "unknown_reason":
        fake.studio_shadowed = {"main": "something else"}
    elif broken == "bad_id":
        fake.studio_shadowed = {"a b <x>": "line_id"}
    elif broken == "older_call_state":
        async def adopted():
            return {"verified": True, "lines": {}}
        fake.adopted = adopted
    else:
        env = env_with_line(tmp_path / "bare")
    r = env.sup.get("/api/lines/shadowed")
    assert r.status_code == 503 and code(r) == ("not_configured" if broken == "no_client" else "dependency_down")


def test_line_by_names_only_users_the_viewer_may_see(tmp_path):
    env = env_with_line(tmp_path)
    env.app.state.ctx.users.add_user("zed", PW, "superuser")
    zed = env.session("zed")
    assert bind(zed).status_code == 200 and bind(zed, to="v001", frm="v002").status_code == 200

    def by(c):
        return c.get("/api/lines").json()["items"][0]["by"]
    assert (by(zed), by(env.admin), by(env.sup)) == ("zed", zed.staff_id, zed.staff_id)


def test_a_line_never_bound_through_the_trail_has_no_stamp(tmp_path):
    env = Env(tmp_path, "one")
    (env.root / "entrypoints.json").write_text(json.dumps({"schema": 1, "default": "main", "lines": {
        "main": {"label": "Main line", "number": None, "flow": NAME, "version": "v001", "exposure": "test_only"}}}))
    item = env.sup.get("/api/lines").json()["items"][0]
    assert item["bound_at"] is None and item["by"] is None and item["test_only"] is True and item["number"] is None


def test_guard_on_every_line_route(tmp_path):
    env = env_with_line(tmp_path)
    anon = env.session("alice")
    anon.cookies.clear()
    assert anon.get("/api/lines").status_code == 401 and anon.post("/api/lines/main/bind", json={}).status_code == 401
    assert env.agent.get("/api/lines").status_code == 403
    before = pins(env)
    for c in (env.sup, env.agent):
        r = bind(c)
        assert r.status_code == 403 and code(r) == "forbidden"
    r = env.admin.post("/api/lines/main/bind", json={"flow": NAME, "version": "v002", "expected": {"flow": NAME, "version": "v001"}})
    assert r.status_code == 403 and code(r) == "csrf_invalid"
    assert pins(env) == before and env.events == []


def test_bind_moves_the_line_audits_and_emits(tmp_path):
    env = env_with_line(tmp_path)
    r = bind(env.admin)
    assert r.status_code == 200
    d = r.json()
    assert (d["id"], d["flow"], d["version"], d["number"], d["label"]) == ("main", NAME, "v002", "+442071234567", "Main line")
    assert d["by"] == "alice" and pins(env) == {"main": (NAME, "v002")}
    assert env.events == [("line.bound", {"line": "main", "flow": NAME, "version": "v002"})]
    assert [(x["outcome"], x["reason"]) for x in env.audit.rows if x["action"] == "lines.bind"] == [("attempt", "ok"), ("success", "ok")]
    assert all(x["resource"] == f"{NAME}@v002" and x["actor"] == env.admin.staff_id for x in env.audit.rows if x["action"] == "lines.bind")
    store.verify_audit(env.root)
    assert json.loads(store._audit_lines(env.root)[-1])["channel"] == "console"


def test_rollback_is_a_bind_to_an_earlier_version(tmp_path):
    env = env_with_line(tmp_path, on="v002")
    r = bind(env.admin, to="v001", frm="v002")
    assert r.status_code == 200 and r.json()["version"] == "v001"


def test_stale_binding_is_409_and_changes_nothing(tmp_path):
    env = env_with_line(tmp_path)
    r = bind(env.admin, to="v002", frm="v002")
    assert r.status_code == 409 and code(r) == "stale_binding" and pins(env) == {"main": (NAME, "v001")}
    assert bind(env.admin, expected_flow="other_flow").status_code == 409
    assert env.events == [] and env.audit.rows[-1]["reason"] == "stale_binding"


def test_two_sessions_the_second_bind_is_stale(tmp_path):
    env = env_with_line(tmp_path)
    other = env.session("alice")
    assert bind(env.admin).status_code == 200
    r = bind(other, to="v001", frm="v001")
    assert r.status_code == 409 and code(r) == "stale_binding"


def test_bind_refused_names_the_reason(tmp_path):
    env = env_with_line(tmp_path, seed="one")
    add(env.root, env.prompts, EXAMPLE_V2)
    for to, reasons in (("v002", ["version_candidate"]), ("v009", ["unknown_version"])):
        r = bind(env.admin, to=to)
        assert r.status_code == 409 and code(r) == "bind_refused" and r.json()["error"]["details"] == {"reasons": reasons}
    assert pins(env) == {"main": (NAME, "v001")} and env.events == []
    assert env.audit.rows[-1]["reason"] == "bind_refused"


def test_bind_to_an_unknown_flow_or_rejected_or_damaged_version_is_refused(tmp_path):
    env = env_with_line(tmp_path)
    assert bind(env.admin, flow="no_such").json()["error"]["details"] == {"reasons": ["unknown_version"]}
    store.rollback(NAME, "bad", actor=ACTOR, channel=CHANNEL, now=clock, root=env.root, cat=CATALOGUE)
    assert bind(env.admin).json()["error"]["details"] == {"reasons": ["version_rejected"]}
    (env.root / NAME / "v001.yaml").write_text("tampered: true\n")
    assert bind(env.admin, to="v001", frm="v001").json()["error"]["details"] == {"reasons": ["version_unverified"]}


def test_unknown_line_and_hostile_ids_are_404_or_400(tmp_path):
    env = env_with_line(tmp_path)
    assert bind(env.admin, line="nope").status_code == 404
    for line in ("..%2f..%2fetc", "%2e%2e", "MAIN", "a%00b"):
        assert bind(env.admin, line=line).status_code in (400, 404)
    for body in ({"flow": "../x", "version": "v002", "expected": {"flow": NAME, "version": "v001"}},
                 {"flow": NAME, "version": "v2", "expected": {"flow": NAME, "version": "v001"}},
                 {"flow": NAME, "version": "v002"}, {"flow": NAME, "version": "v002", "expected": {"flow": NAME, "version": "v001"}, "x": 1}):
        r = env.admin.post("/api/lines/main/bind", json=body, headers=env.admin.h)
        assert r.status_code in (400, 422) and r.json()["error"]["ref"]
    assert pins(env) == {"main": (NAME, "v001")}


def test_adopter_refusal_puts_the_line_back_and_answers_409(tmp_path):
    seen = []

    def adopt(flow, version):
        seen.append((flow, version, pins(env)))
        return AdoptResult(False, "not_loaded")
    env = env_with_line(tmp_path, adopt=adopt)
    r = bind(env.admin)
    assert r.status_code == 409 and code(r) == "bind_refused" and r.json()["error"]["details"] == {"reasons": ["not_loaded"]}
    assert seen == [(NAME, "v002", {"main": (NAME, "v002")})]
    assert pins(env) == {"main": (NAME, "v001")} and env.events == []
    assert env.audit.rows[-1]["reason"] == "bind_refused" and env.audit.rows[-1]["outcome"] == "refused"
    store.verify_audit(env.root)
    rows = [json.loads(x) for x in store._audit_lines(env.root)]
    assert [x["action"] for x in rows[-2:]] == ["bind", "bind"]


def test_adopter_refusal_text_is_never_echoed(tmp_path):
    env = env_with_line(tmp_path, adopt=lambda f, v: AdoptResult(False, "Free text with spaces!"))
    assert bind(env.admin).json()["error"]["details"] == {"reasons": ["adopt_refused"]}


def test_adopter_that_raises_is_503_and_rolled_back(tmp_path):
    def adopt(flow, version):
        raise ConnectionError("call-state at 10.0.0.9 is down")
    env = env_with_line(tmp_path, adopt=adopt)
    r = bind(env.admin)
    assert r.status_code == 503 and code(r) == "dependency_down" and "10.0.0.9" not in r.text
    assert pins(env) == {"main": (NAME, "v001")} and env.events == []
    assert env.audit.rows[-1]["reason"] == "bind_refused"


def test_adopter_that_accepts_gets_the_new_pin(tmp_path):
    calls = []
    env = env_with_line(tmp_path, adopt=lambda f, v: calls.append((f, v)) or AdoptResult(True))
    assert bind(env.admin).status_code == 200 and calls == [(NAME, "v002")]


def test_audit_down_means_503_and_nothing_changes(tmp_path):
    env = env_with_line(tmp_path)
    env.audit.fail = True
    r = bind(env.admin)
    assert r.status_code == 503 and code(r) == "audit_unavailable"
    assert pins(env) == {"main": (NAME, "v001")} and env.events == []


def test_a_failing_event_sink_does_not_undo_a_bind(tmp_path):
    env = env_with_line(tmp_path)
    env.cfg.publish_event = lambda k, p: 1 / 0
    assert bind(env.admin).status_code == 200 and pins(env) == {"main": (NAME, "v002")}


def test_a_flows_lock_timeout_on_bind_is_409_with_a_fixed_reason(tmp_path, monkeypatch):
    from synapse.flow.lock import LockTimeout

    def busy(*a, **k):
        raise LockTimeout("flows lock not free after 30s /secret/path/.lock")
    env = env_with_line(tmp_path)
    monkeypatch.setattr(lines, "bind", busy)
    r = bind(env.admin)
    assert r.status_code == 409 and code(r) == "flows_busy" and "secret" not in r.text
    assert pins(env) == {"main": (NAME, "v001")}


def test_lock_timeout_after_the_bind_commits_still_reports_it_done_and_emits(tmp_path, monkeypatch):
    from synapse.flow.lock import LockTimeout
    env = env_with_line(tmp_path)
    real, state = lines.list_lines, {"bound": False}
    real_bind = lines.bind

    def bind_then_mark(*a, **k):
        real_bind(*a, **k)
        state["bound"] = True

    def list_busy_after(*a, **k):
        if state["bound"]:
            raise LockTimeout("flows lock not free after 30s /secret/path/.lock")
        return real(*a, **k)
    monkeypatch.setattr(lines, "bind", bind_then_mark)
    monkeypatch.setattr(lines, "list_lines", list_busy_after)
    r = bind(env.admin)
    assert r.status_code == 200 and (r.json()["flow"], r.json()["version"]) == (NAME, "v002") and "secret" not in r.text
    assert r.json()["bound_at"] is None and r.json()["by"] == "alice"
    assert env.events == [("line.bound", {"line": "main", "flow": NAME, "version": "v002"})]
    assert [x["outcome"] for x in env.audit.rows if x["action"] == "lines.bind"] == ["attempt", "success"]


def test_lock_timeout_in_the_bind_itself_closes_the_attempt_row(tmp_path, monkeypatch):
    from synapse.flow.lock import LockTimeout

    def busy(*a, **k):
        raise LockTimeout("flows lock not free after 30s /secret/path/.lock")
    env = env_with_line(tmp_path)
    monkeypatch.setattr(lines, "bind", busy)
    assert bind(env.admin).status_code == 409
    rows = [x for x in env.audit.rows if x["action"] == "lines.bind"]
    assert [(x["outcome"], x["reason"]) for x in rows] == [("attempt", "ok"), ("refused", "flows_busy")]
    assert "secret" not in json.dumps(env.audit.rows)


def _after_bind(env, monkeypatch, read):
    """The post-commit read (list_lines after lines.bind committed) misbehaves as `read` says."""
    real, real_bind, state = lines.list_lines, lines.bind, {"bound": False}

    def bind_then_mark(*a, **k):
        real_bind(*a, **k)
        state["bound"] = True
    monkeypatch.setattr(lines, "bind", bind_then_mark)
    monkeypatch.setattr(lines, "list_lines", lambda *a, **k: read(real(*a, **k)) if state["bound"] else real(*a, **k))


def _unreadable(rows):
    raise store.FlowRegistryError("/secret/path")


@pytest.mark.parametrize("read", [lambda rows: [], _unreadable], ids=["line_missing", "store_unreadable"])
def test_a_missing_line_or_unreadable_store_after_the_commit_is_still_a_200(tmp_path, monkeypatch, read):
    env = env_with_line(tmp_path)
    _after_bind(env, monkeypatch, read)
    r = bind(env.admin)
    assert r.status_code == 200 and r.json()["version"] == "v002" and "secret" not in r.text
    assert env.events == [("line.bound", {"line": "main", "flow": NAME, "version": "v002"})]
    assert [x["outcome"] for x in env.audit.rows if x["action"] == "lines.bind"] == ["attempt", "success"]


def test_a_failed_rollback_closes_the_attempt_with_an_error_row(tmp_path, monkeypatch):
    real_bind, n = lines.bind, {"n": 0}

    def bind_once(*a, **k):
        n["n"] += 1
        if n["n"] > 1:
            raise OSError("/secret/path disk full")
        real_bind(*a, **k)
    env = env_with_line(tmp_path, adopt=lambda f, v: AdoptResult(False, "boom"))
    monkeypatch.setattr(lines, "bind", bind_once)
    r = bind(env.admin)
    assert r.status_code == 503 and code(r) == "dependency_down" and "secret" not in r.text
    rows = [x for x in env.audit.rows if x["action"] == "lines.bind"]
    assert [(x["outcome"], x["reason"]) for x in rows] == [("attempt", "ok"), ("error", "upstream_down")]
    assert env.events == [] and "secret" not in json.dumps(env.audit.rows)


@pytest.mark.parametrize("exc", [store.FlowRegistryError, OSError])
def test_a_store_failure_inside_the_bind_closes_the_attempt_once(tmp_path, monkeypatch, exc):
    def boom(*a, **k):
        raise exc("/secret/path")
    env = env_with_line(tmp_path)
    monkeypatch.setattr(lines, "bind", boom)
    r = bind(env.admin)
    assert r.status_code == 503 and code(r) == "dependency_down" and "secret" not in r.text
    rows = [x for x in env.audit.rows if x["action"] == "lines.bind"]
    assert [(x["outcome"], x["reason"]) for x in rows] == [("attempt", "ok"), ("error", "upstream_down")]


def test_an_audit_failure_while_closing_a_bind_fails_closed(tmp_path, monkeypatch):
    from synapse.flow.lock import LockTimeout

    def busy(*a, **k):
        raise LockTimeout("x")
    env = env_with_line(tmp_path)
    monkeypatch.setattr(lines, "bind", busy)
    real = env.audit.write

    def write(actor, action, resource, outcome, call_id=None, reason=None):
        if outcome == "refused":
            raise OSError("disk full")
        real(actor, action, resource, outcome, call_id, reason)
    monkeypatch.setattr(env.audit, "write", write)
    r = bind(env.admin)
    assert r.status_code == 503 and code(r) == "audit_unavailable"


def test_a_not_bindable_value_error_writes_one_refused_row_and_no_error_row(tmp_path, monkeypatch):
    def not_bindable(*a, **k):
        raise ValueError("/secret/path not bindable")
    env = env_with_line(tmp_path)
    monkeypatch.setattr(lines, "bind", not_bindable)
    r = bind(env.admin)
    assert r.status_code == 409 and code(r) == "bind_refused" and "secret" not in r.text
    rows = [x for x in env.audit.rows if x["action"] == "lines.bind"]
    assert [(x["outcome"], x["reason"]) for x in rows] == [("attempt", "ok"), ("refused", "bind_refused")]
    assert "secret" not in json.dumps(env.audit.rows)


def numbers(env):
    return {k: v["number"] for k, v in json.loads((env.root / "entrypoints.json").read_text())["lines"].items()}


def set_number(c, number, line="main", v="v001"):
    return c.post(f"/api/lines/{line}/bind", headers=c.h,
                  json={"flow": NAME, "version": v, "expected": {"flow": NAME, "version": v}, "number": number})


def test_bind_sets_changes_and_unbinds_a_number_and_absent_keeps_it(tmp_path):
    env = env_with_line(tmp_path)
    r = set_number(env.admin, "+15550100001")
    assert r.status_code == 200 and r.json()["number"] == "+15550100001" and numbers(env) == {"main": "+15550100001"}
    assert bind(env.admin).json()["number"] == "+15550100001"
    assert set_number(env.admin, None, v="v002").json()["number"] is None and numbers(env) == {"main": None}
    assert [(x["outcome"], x["reason"]) for x in env.audit.rows if x["action"] == "lines.bind"][:2] == [("attempt", "ok"), ("success", "ok")]
    store.verify_audit(env.root)


@pytest.mark.parametrize("bad", ["15550100001", "+0555010000", "+1555", "+1555010000099999", "+1 555 010 0001", "abc", 5])
def test_bind_refuses_a_malformed_number(tmp_path, bad):
    env = env_with_line(tmp_path)
    r = set_number(env.admin, bad)
    assert r.status_code == 422 and numbers(env) == {"main": "+442071234567"}
    assert not isinstance(bad, str) or bad not in r.text


def test_a_number_on_another_line_is_refused_without_echo(tmp_path):
    env = env_with_line(tmp_path)
    lines.bind("other", NAME, "v001", number="+15550100002", label="Other", exposure="public", actor=ACTOR,
               channel=CHANNEL, approval=None, now=clock, root=env.root)
    r = set_number(env.admin, "+15550100002")
    assert r.status_code == 409 and code(r) == "number_taken" and "5550100002" not in r.text
    assert numbers(env) == {"main": "+442071234567", "other": "+15550100002"}
    assert env.audit.rows[-1]["reason"] == "number_taken"
    assert set_number(env.admin, "+442071234567").status_code == 200


def test_two_spellings_of_one_number_cannot_sit_on_two_lines(tmp_path):
    env = env_with_line(tmp_path)
    lines.bind("other", NAME, "v001", number="15550100002", label="Other", exposure="public", actor=ACTOR,
               channel=CHANNEL, approval=None, now=clock, root=env.root)
    r = set_number(env.admin, "+15550100002")
    assert r.status_code == 409 and code(r) == "number_taken" and numbers(env)["main"] == "+442071234567"
    with pytest.raises(ValueError):
        lines.bind("third", NAME, "v001", number="+15550100002", label="T", exposure="public", actor=ACTOR,
                   channel=CHANNEL, approval=None, now=clock, root=env.root)


def create(c, line="cards", flow=NAME, version="v001", **extra):
    return c.post("/api/lines", headers=c.h, json={"id": line, "label": "Cards", "flow": flow, "version": version, **extra})


def test_create_makes_a_line_audits_and_emits(tmp_path):
    env = Env(tmp_path, "two")
    r = create(env.admin, number="+442071234567")
    assert r.status_code == 201
    d = r.json()
    assert (d["id"], d["flow"], d["version"], d["number"], d["label"], d["test_only"], d["by"]) == (
        "cards", NAME, "v001", "+442071234567", "Cards", False, "alice")
    assert pins(env) == {"cards": (NAME, "v001")}
    assert env.events == [("line.bound", {"line": "cards", "flow": NAME, "version": "v001"})]
    assert [(x["outcome"], x["reason"]) for x in env.audit.rows if x["action"] == "lines.bind"] == [("attempt", "ok"), ("success", "ok")]
    store.verify_audit(env.root)


def test_create_twice_is_unchanged_and_a_different_binding_names_the_rebind_route(tmp_path):
    env = Env(tmp_path, "two")
    assert create(env.admin).status_code == 201
    audit_len, events = len(env.audit.rows), list(env.events)
    again = create(env.admin)
    assert again.status_code == 200 and again.json()["id"] == "cards" and env.audit.rows[audit_len:] == [] and env.events == events
    r = create(env.admin, version="v002")
    assert r.status_code == 409 and code(r) == "line_exists" and "/api/lines/cards/bind" in r.json()["error"]["message"]
    assert pins(env) == {"cards": (NAME, "v001")} and env.audit.rows[-1]["reason"] == "bind_refused"


def test_create_refusals_leave_nothing_behind(tmp_path):
    env = env_with_line(tmp_path)
    r = create(env.admin, number="+442071234567")
    assert r.status_code == 409 and code(r) == "number_taken"
    r = create(env.admin, version="v009")
    assert r.status_code == 409 and r.json()["error"]["details"] == {"reasons": ["unknown_version"]}
    assert code(create(env.admin, line="Bad Id")) in ("invalid_request", "invalid_body") and pins(env) == {"main": (NAME, "v001")}


def test_create_needs_lines_bind_and_a_csrf_token(tmp_path):
    env = Env(tmp_path, "two")
    anon = env.session("alice")
    anon.cookies.clear()
    assert anon.post("/api/lines", json={}).status_code == 401
    for c in (env.sup, env.agent):
        r = create(c)
        assert r.status_code == 403 and code(r) == "forbidden"
    r = env.admin.post("/api/lines", json={"id": "cards", "label": "Cards", "flow": NAME, "version": "v001"})
    assert r.status_code == 403 and code(r) == "csrf_invalid" and not (env.root / "entrypoints.json").exists()


def test_create_is_put_back_when_call_state_refuses(tmp_path):
    env = Env(tmp_path, "two", adopt=lambda flow, version: AdoptResult(False, "not_adopted"))
    r = create(env.admin)
    assert r.status_code == 409 and code(r) == "bind_refused" and r.json()["error"]["details"] == {"reasons": ["not_adopted"]}
    assert pins(env) == {} and env.audit.rows[-1]["reason"] == "bind_refused"
