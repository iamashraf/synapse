"""A studio version promoted to live reaches callers: the studio publishes a signed bundle after every operation,
call-state verifies it read-only with its own key ring, resolves studio lines before flows/, and pins the version per call.
Driven through the real studio HTTP routes, the real reconcile and call-state's real POST /calls."""
import threading
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from flow_fixtures import example_data
from flow_registry_fixtures import ACTOR, CHANNEL, add, clock, publish, roots
from synapse.audit.keys import keygen
from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.callstate.studiosnap import StudioSnapshot
from synapse.flow import lines, loader
from synapse.prompts.registry import PROMPTS_ROOT
from synapse.studio import bundle
from synapse.studio.api import staff
from synapse.studio.service import Publisher, make_publisher
from seeded import seeded_db
from test_studio_api_lifecycle import Env

ORIGIN = "http://127.0.0.1:8800"
LINE = "studio_demo"


def binding(flow="demo_flow", version="v001", exposure="test_only", line=LINE, number=None):
    return {"line": line, "label": "Studio demo", "number": number, "flow": flow, "version": version, "exposure": exposure}


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Wired:
    """The studio (lifecycle routes, publisher hook) and call-state (flows/ with line main, plus the studio bundle)."""

    def __init__(self, tmp_path):
        self.tmp, self.pub, self.keys = tmp_path, tmp_path / "published", tmp_path / "bundle-keys"
        keygen(self.keys)
        seeded_db(tmp_path / "s.db")  # the studio holds the seed agents the flows name
        self.env = Env(tmp_path)
        self.env.s.activeset = lambda: bundle.store_activeset(self.env.store)  # as build_service wires it
        self.publisher = Publisher(self.env.store, self.pub, bundle.KeyRing(self.keys))
        self.env.s.on_change = self.publisher.run
        self.flows, self.prompts = roots(tmp_path)
        add(self.flows, self.prompts)
        publish(self.flows, self.prompts, "v001")
        lines.bind("main", "lost_card_line", "v001", number="+15550000001", label="main", exposure="public", actor=ACTOR,
                   channel=CHANNEL, approval=None, now=clock, root=self.flows)
        self.rows = []
        self.now = [0.0]

    def snapshot(self):
        return StudioSnapshot(self.pub, self.keys, prompts_root=PROMPTS_ROOT, audit=lambda *r: self.rows.append(r),
                              clock=lambda: self.now[0])

    def callstate(self, snap=None):
        self.snap = snap or self.snapshot()
        app = create_app(dispatcher=Dispatcher(), audit_path=str(self.tmp / "audit.jsonl"), flows_root=self.flows,
                         prompts_root=self.prompts, studio_snapshot=self.snap,
                         limiter=InMemoryCallLimiter(1000, 60.0, 1000, 600.0, 100, 1000))
        self.app = app
        return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})

    def live(self, kind, name, body):
        d = self.env.store.get_draft(kind, name)
        if d is None:
            return self.env.live(kind, name, body)
        r = self.env.call("PUT", f"/internal/studio/v1/blocks/{kind}/{name}/draft", json={"body": body},
                          headers={"if-match": f'"{d.rev}"'})
        assert r.status_code == 200, r.text
        v = self.env.publish(kind, name).json()["version"]
        for r in (self.env.gate(v, kind, name), self.env.promote(v, "test", kind, name)):
            assert r.status_code == 200, r.text
        r = self.env.promote(v, "live", kind, name)
        assert r.status_code == 200, r.text
        return v

    def live_flow(self, data=None, name="demo_flow"):
        return self.live("flow", name, data or example_data())

    def live_binding(self, body=None, name=LINE):
        return self.live("binding", name, body or binding())

    def tick(self):
        self.now[0] += 2.0  # past CHECK_EVERY: the next call stats the pointer again


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    monkeypatch.setenv("CALL_ALLOW_TEST_LINES", "1")
    wired = Wired(tmp_path)
    yield wired
    wired.env.store.close()


def start(c, **body):
    r = c.post("/calls", json=body)
    return r


def pinned(w, r):
    return w.app.state.calls[r.json()["call_id"]]["flow"]


def changed_example(text):
    data = example_data()
    data["description"] = text
    return data


# -- the whole path

def test_promoted_flow_and_test_line_reach_a_caller(w):
    w.live_flow()
    w.live_binding()
    assert (w.pub / "CURRENT").is_file()  # the hook published: nothing else ran reconcile
    c = w.callstate()
    f = pinned(w, start(c, line=LINE, test=True))
    assert (f["line"], f["name"], f["version"]) == (LINE, "demo_flow", "v001")
    assert f["studio"]["binding_version"] == "v001" and f["studio"]["seq"] >= 2
    assert ("studio_store", "loaded", f"seq {f['studio']['seq']}") in w.rows


def test_the_snapshot_lists_the_document_and_sha_of_each_line_it_serves(w):
    assert w.callstate() and w.app.state.studio.docs() == []
    w.live_flow()
    w.live_binding()
    c = w.callstate()
    f = pinned(w, start(c, line=LINE, test=True))
    [(doc, sha)] = w.app.state.studio.docs()
    assert sha == f["sha256"] and loader.sha256(doc) == sha


def test_test_only_line_needs_the_test_flag(w):
    w.live_flow()
    w.live_binding()
    c = w.callstate()
    assert start(c, line=LINE).status_code == 503


def test_shell_lines_unchanged_beside_the_studio(w):
    w.live_flow()
    w.live_binding()
    c = w.callstate()
    f = pinned(w, start(c))
    assert (f["line"], f["name"]) == ("main", "lost_card_line") and "seq" not in f.get("studio", {})  # a flows/ line


def test_a_studio_binding_cannot_take_a_shell_line(w):
    w.live_flow()
    w.live_binding(binding(line="main", exposure="public"), name="main")
    c = w.callstate()
    f = pinned(w, start(c))
    assert f["name"] == "lost_card_line" and "seq" not in f.get("studio", {})
    assert ("studio_store", "shadowed", "line/main line_id") in w.rows  # flows/ keeps it, and says so
    assert w.snap.adopted()["shadowed"] == {"main": "line_id"}


def test_a_studio_number_flows_also_holds_stays_with_flows_and_says_so_once(w, caplog):
    w.live_flow()
    w.live_binding(binding(exposure="public", number="15550000001"))  # flows/ line main's number, spelt without the +
    c = w.callstate()
    for _ in range(2):
        w.tick()
        assert pinned(w, start(c, to_number="+15550000001"))["line"] == "main"  # as built: flows/ answers the number
    assert [r for r in w.rows if r[1] == "shadowed"] == [("studio_store", "shadowed", f"line/{LINE} number (main)")]
    assert w.snap.adopted()["shadowed"] == {LINE: "number (main)"}
    assert f"studio lines shadowed by flows/: line/{LINE} number (main)" in caplog.text
    alerts = w.app.state.service.alerts([], [], [], 2_000_000_000.0)  # what the staff alerts feed shows
    assert [(a["kind"], a["detail_code"]) for a in alerts] == [("studio_shadowed", "studio_lines_shadowed")]
    lines.bind("main", "lost_card_line", "v001", number="+15550000002", label="main", exposure="public", actor=ACTOR,
               channel=CHANNEL, approval=None, now=clock, root=w.flows)
    w.tick()
    start(c, to_number="+15550000001")  # this call kicks the background reload of the changed flows/
    kick = w.app.state.flows._kick  # held from the call until the reload thread is done
    assert kick.acquire(timeout=30)
    kick.release()
    assert pinned(w, start(c, to_number="+15550000001"))["line"] == LINE  # the next call serves the reloaded flows/
    assert [r for r in w.rows if r[1] == "shadowed"][-1] == ("studio_store", "shadowed", "none")  # the end is said too


def test_dialled_public_studio_number(w):
    w.live_flow()
    w.live_binding(binding(exposure="public", number="+15550000099"))
    c = w.callstate()
    f = pinned(w, start(c, to_number="+15550000099"))
    assert f["line"] == LINE


def test_two_lines_gated_with_one_number_cannot_both_go_live(w):
    w.live_flow()
    e, vs = w.env, {}
    for name in ("line_a", "line_b"):  # both pass the draft check and reach test before either is live
        assert e.draft("binding", name, binding(line=name, exposure="public", number="+15550000099")).status_code == 201
        vs[name] = v = e.publish("binding", name).json()["version"]
        for r in (e.gate(v, "binding", name), e.promote(v, "test", "binding", name)):
            assert r.status_code == 200, r.text
    assert e.promote(vs["line_a"], "live", "binding", "line_a").status_code == 200
    r = e.promote(vs["line_b"], "live", "binding", "line_b")
    assert r.status_code != 200 and "revalidate" in r.text
    assert w.env.store.active_version("binding", "line_b") is None


# -- a call keeps its version for the whole call

def test_pin_holds_across_a_promotion(w):
    w.live_flow()
    w.live_binding()
    c = w.callstate()
    first = start(c, line=LINE, test=True)
    v2 = w.live_flow(changed_example("second version"))
    w.live_binding(binding(version=v2))
    w.tick()
    second = start(c, line=LINE, test=True)
    assert pinned(w, second)["version"] == v2 == "v002"
    f = pinned(w, first)
    assert f["version"] == "v001" and f["doc"]["description"] == example_data()["description"]


def test_binding_stays_on_its_flow_version_after_the_flow_alone_is_promoted(w):
    w.live_flow()
    w.live_binding()
    w.live_flow(changed_example("second version"))
    c = w.callstate()
    assert pinned(w, start(c, line=LINE, test=True))["version"] == "v001"  # the retired version, still bound


def test_a_flow_release_keeps_a_line_pinned_to_the_previous_flow_version_whose_agent_moved_on(w):
    w.live_flow()
    w.live_binding()
    body = dict(w.env.store.active_version("agent", "lost_card").body, limits={"max_tool_steps": 3, "max_turns": 39})
    promote = w.env.promote

    def seen_then_promote(v, env, kind, name):  # going live needs the promoter to have read the agent's impact
        assert w.env.call("GET", f"/internal/studio/v1/blocks/agent/{name}/impact?version={v}").status_code == 200
        return promote(v, env, kind, name)
    w.env.promote = seen_then_promote
    assert w.live("agent", "lost_card", body) == "v002"
    w.env.promote = promote
    assert w.live_flow(changed_example("second version")) == "v002"  # locks lost_card v002; retires flow v001
    c = w.callstate()
    assert w.snap.index.dropped == {}
    f = pinned(w, start(c, line=LINE, test=True))
    assert (f["version"], f["studio"]["binding_version"]) == ("v001", "v001")
    assert f["doc"]["description"] == example_data()["description"]
    assert f["studio"]["agents"]["lost_card"]["version"] == "v001"  # the agent version flow v001 locks, not the new one


# -- kill switch and disable

def test_kill_switch_drops_studio_lines_and_keeps_shell_lines(w):
    w.live_flow()
    w.live_binding()
    c = w.callstate()
    assert start(c, line=LINE, test=True).status_code == 200
    r = w.env.call("PUT", "/internal/studio/v1/kill-switch", json={"on": True, "reason_code": "incident"})
    assert r.status_code == 200, r.text
    w.tick()
    assert start(c, line=LINE, test=True).status_code == 503
    assert start(c).status_code == 200 and w.snap.kill


def test_kill_record_alone_is_honoured_when_the_bundle_breaks(w):
    w.live_flow()
    w.live_binding()
    w.callstate()
    w.env.store.meta_set("kill_switch", "1")
    w.env.store.meta_incr("desired_seq")
    w.publisher.run()
    cur = w.pub / (w.pub / "CURRENT").read_text().split()[0]
    (cur / "bindings.json").write_text("{}")  # the bundle fails its hash; the KILL record still verifies
    w.tick()
    w.snap.check_reload()
    assert w.snap.kill and w.snap.index is None


def test_disabled_binding_makes_the_line_unavailable(w):
    w.live_flow()
    v = w.live_binding()
    c = w.callstate()
    r = w.env.call("POST", w.env.vpath(v, "binding", LINE) + "/disable", json={"reason_code": "incident"},
                   headers={"if-match": f'"{w.env.sha(v, "binding", LINE)}"'})
    assert r.status_code == 200, r.text
    w.tick()
    assert start(c, line=LINE, test=True).status_code == 503


# -- tampering and faults fall back to flows/

def test_tampered_bundle_keeps_the_last_good_and_audits_once(w):
    w.live_flow()
    w.live_binding()
    c = w.callstate()
    w.live_flow(changed_example("second version"))
    w.live_binding(binding(version="v002"))
    cur = w.pub / (w.pub / "CURRENT").read_text().split()[0]
    doc = cur / "flows/demo_flow/v002.json"
    doc.write_bytes(doc.read_bytes().replace(b"second version", b"evil version!!"))
    w.tick()
    for _ in range(3):
        f = pinned(w, start(c, line=LINE, test=True))
        w.tick()
    assert f["version"] == "v001"  # the last good bundle
    assert [r for r in w.rows if r[1] == "refused"] == [("studio_store", "refused", "file_hash")]


def test_bundle_signed_with_another_key_is_refused(w, tmp_path):
    w.live_flow()
    w.live_binding()
    other = tmp_path / "other-keys"
    keygen(other)
    snap = StudioSnapshot(w.pub, other, prompts_root=PROMPTS_ROOT, audit=lambda *r: w.rows.append(r))
    assert snap.index is None and ("studio_store", "refused", "manifest_mac") in w.rows
    c = w.callstate(snap)
    assert start(c, line=LINE, test=True).status_code == 503 and start(c).status_code == 200


def test_no_bundle_yet_is_not_a_fault(w):
    c = w.callstate()
    assert start(c).status_code == 200 and w.rows == []


def test_unreadable_key_ring_serves_flows_only(w, tmp_path):
    w.live_flow()
    w.live_binding()
    snap = StudioSnapshot(w.pub, tmp_path / "missing", prompts_root=PROMPTS_ROOT, audit=lambda *r: w.rows.append(r))
    c = w.callstate(snap)
    assert start(c).status_code == 200 and ("studio_store", "refused", "key_ring") in w.rows


def test_key_rotation_reader_first(w):
    w.live_flow()
    w.live_binding()
    c = w.callstate()
    keygen(w.keys)  # the second key: the publisher signs with it from the next run, call-state reads the ring again
    w.live_flow(changed_example("second version"))
    w.live_binding(binding(version="v002"))
    assert json.loads(next((w.pub / (w.pub / "CURRENT").read_text().split()[0]).glob("manifest.json")).read_text())["kid"] == "k0002"
    w.tick()
    assert pinned(w, start(c, line=LINE, test=True))["version"] == "v002"


# -- the studio side: a publish failure never fails the operation

def test_publish_failure_never_fails_the_operation_and_the_loop_catches_up(w, monkeypatch):
    w.live_flow()
    calls = []

    def broken(*a, **k):
        calls.append(1)
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(bundle, "reconcile", broken)
        w.live_binding()  # every step still answers 200
    assert calls
    w.publisher.run()  # what the 5 s loop does
    c = w.callstate()
    assert start(c, line=LINE, test=True).status_code == 200


def test_make_publisher_needs_both_settings_and_its_own_ring(tmp_path):
    store = object()
    assert make_publisher(store, {}) is None
    with pytest.raises(ValueError):
        make_publisher(store, {"STUDIO_PUBLISHED": str(tmp_path)})
    keygen(tmp_path / "k")
    with pytest.raises(ValueError):
        make_publisher(store, {"STUDIO_PUBLISHED": str(tmp_path / "p"), "STUDIO_BUNDLE_KEY_DIR": str(tmp_path / "k"),
                               "AUDIT_KEY_DIR": str(tmp_path / "k")})


def test_snapshot_refuses_the_audit_ring(tmp_path):
    with pytest.raises(ValueError):
        StudioSnapshot.from_env({"STUDIO_PUBLISHED": "/p", "STUDIO_BUNDLE_KEY_DIR": str(tmp_path), "AUDIT_KEY_DIR": str(tmp_path)},
                                prompts_root=PROMPTS_ROOT, audit=lambda *r: None)
    assert StudioSnapshot.from_env({}, prompts_root=PROMPTS_ROOT, audit=lambda *r: None).resolve("x", True) is None


def test_no_file_read_between_checks(w, monkeypatch):
    w.live_flow()
    w.live_binding()
    c = w.callstate()
    stats = []
    real = os.stat
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: (stats.append(str(p)), real(p, *a, **k))[1])
    for _ in range(20):
        start(c, line=LINE, test=True)
    assert not [s for s in stats if str(w.pub) in s]  # the clock did not move: no stat of the bundle at all


def test_callstate_imports_no_langgraph():
    import subprocess
    import sys
    code = ("import sys, synapse.callstate.app; bad = [m for m in sys.modules if m.split('.')[0] in ('langgraph', 'langchain_core')"
            " or m == 'synapse.studio.compilecheck']; print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr[-500:]


def test_compose_mounts_the_bundle_read_only_in_callstate_with_its_own_ring():
    import yaml
    c = yaml.safe_load((Path(__file__).parents[1] / "deploy/compose.yaml").read_text())["services"]
    cs, st = c["callstate"], c["studio"]
    assert "studio-published:/published:ro" in cs["volumes"] and "studio-published:/published" in st["volumes"]
    for svc in (cs, st):
        env = svc["environment"]
        assert env["STUDIO_PUBLISHED"] == "/published" and env["STUDIO_BUNDLE_KEY_DIR"] == "/run/studio-bundle-keys"
        assert env["STUDIO_BUNDLE_KEY_DIR"] != env["AUDIT_KEY_DIR"]
        assert "../.secrets/studio/bundle-keys:/run/studio-bundle-keys:ro" in svc["volumes"]
    # no other service sees the bundle or its key ring
    others = [n for n, s in c.items() if n not in ("callstate", "studio")
              and any("studio-published" in str(v) or "bundle-keys" in str(v) for v in s.get("volumes", []))]
    assert others == []



def test_rotation_signs_with_the_new_key_without_any_operation(w):
    w.live_flow()
    w.live_binding()
    c = w.callstate()
    keygen(w.keys)
    w.publisher.run()  # what the 5 s loop does: no lifecycle operation happened
    cur = w.pub / (w.pub / "CURRENT").read_text().split()[0]
    assert json.loads((cur / "manifest.json").read_text())["kid"] == "k0002"
    w.tick()
    assert start(c, line=LINE, test=True).status_code == 200


def test_an_image_hash_change_republishes_without_any_operation(w, monkeypatch):
    """fpv2 F3: a new image moves the catalogue hash; call-state refuses the old bundle as stale_image until the publisher
    signs one with the new hash, which the 5 s loop does once, by itself."""
    w.live_flow()
    w.live_binding()
    seq = int(w.env.store.meta_get("published_seq"))
    from synapse.callstate import studiosnap
    monkeypatch.setattr(bundle, "CATALOGUE_SHA", "1" * 64)
    monkeypatch.setattr(studiosnap, "EXPECT", bundle.Expected("1" * 64, bundle.FLOOR_SHA256, bundle.PACKS_SHA256))
    w.publisher.run()
    w.publisher.run()  # the second run finds the hash current: no further bump
    assert int(w.env.store.meta_get("published_seq")) == int(w.env.store.meta_get("desired_seq")) == seq + 1
    cur = w.pub / (w.pub / "CURRENT").read_text().split()[0]
    assert json.loads((cur / "manifest.json").read_text())["catalogue_sha256"] == "1" * 64
    assert start(w.callstate(), line=LINE, test=True).status_code == 200


def test_a_failing_publish_logs_once_per_reason_not_every_run(w, monkeypatch, caplog):
    faults = iter([bundle.BundleError("body_invalid")] * 3 + [bundle.BundleError("publish_locked"), None,
                                                              bundle.BundleError("publish_locked")])

    def reconcile(*a, **k):
        if (e := next(faults)) is not None:
            raise e
    monkeypatch.setattr(bundle, "reconcile", reconcile)
    for _ in range(6):
        w.publisher.run()
    got = [r.getMessage() for r in caplog.records if "publish failed" in r.getMessage()]
    assert got == ["studio bundle publish failed: BundleError body_invalid", "studio bundle publish failed: BundleError publish_locked",
                   "studio bundle publish failed: BundleError publish_locked"]  # the success between resets it


def test_build_service_wires_the_publisher_and_the_store_activeset(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    from test_studio_api_foundation import Chain
    keygen(tmp_path / "bk")
    env = {"STUDIO_DB": str(tmp_path / "s.db"), "STUDIO_PUBLISHED": str(tmp_path / "pub"),
           "STUDIO_BUNDLE_KEY_DIR": str(tmp_path / "bk"), "AUDIT_KEY_DIR": str(tmp_path / "ak")}
    from synapse.studio import service
    app = service.build_service(env, chain=Chain(), staff=staff.TestStaff(), port=80)
    assert isinstance(app.state.publisher, Publisher)
    app.state.publisher.run()
    assert (tmp_path / "pub" / "CURRENT").is_file()  # an empty studio publishes an empty, signed bundle


def test_callstate_builds_the_snapshot_from_its_environment(w, monkeypatch):
    w.live_flow()
    w.live_binding()
    monkeypatch.setenv("STUDIO_PUBLISHED", str(w.pub))
    monkeypatch.setenv("STUDIO_BUNDLE_KEY_DIR", str(w.keys))
    app = create_app(dispatcher=Dispatcher(), audit_path=str(w.tmp / "audit.jsonl"), flows_root=w.flows,
                     prompts_root=PROMPTS_ROOT, limiter=InMemoryCallLimiter(1000, 60.0, 1000, 600.0, 100, 1000))
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    r = c.post("/calls", json={"line": LINE, "test": True})
    assert r.status_code == 200, r.text
    rows = [json.loads(x) for x in (w.tmp / "audit.jsonl").read_text().splitlines()]
    assert any(x["action"] == "studio_store" and x["outcome"] == "loaded" for x in rows)


def test_adoption_and_configuration_are_logged_without_secrets(w, caplog):
    caplog.set_level("INFO", logger="synapse.callstate.studiosnap")
    StudioSnapshot.from_env({}, prompts_root=PROMPTS_ROOT, audit=lambda *r: None)
    assert "STUDIO_PUBLISHED unset, STUDIO_BUNDLE_KEY_DIR unset" in caplog.text
    w.live_flow()
    w.live_binding()
    w.callstate()
    assert "studio bundle loaded: seq" in caplog.text and str(w.keys) not in caplog.text


def test_a_binding_whose_line_is_not_its_name_is_refused_at_submit_not_dropped_by_the_reader(w):
    w.live_flow()
    e = w.env
    assert e.draft("binding", "line_x", binding(line=LINE)).status_code == 201
    t = e.call("POST", "/internal/studio/v1/blocks/binding/line_x/draft/test")
    assert t.status_code == 200 and [i["code"] for i in t.json()["issues"]] == ["line_mismatch"]
    r = e.publish("binding", "line_x")
    assert r.status_code == 400 and r.json()["error"]["code"] == "validation_failed", r.text
    assert e.store.list_versions("binding", "line_x", after=None, limit=10).items == ()
