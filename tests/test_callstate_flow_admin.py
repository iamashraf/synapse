"""Publish-to-call: POST /staff/flows/reload and GET /staff/flows/adopted (build group D)."""
import json
import os
import shutil
import threading
import time

import pytest
from fastapi.testclient import TestClient

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import ACTOR, CHANNEL, EXAMPLE_V2, add, clock, publish, roots
from synapse.callstate.app import create_app
from synapse.callstate.flowsnap import set_sha
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.flow import lines, loader, store
from seeded import CATALOGUE

ORIGIN = "http://127.0.0.1:8800"
STAFF = "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"
H = {"X-Staff-Token": STAFF}


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


def bind(root, line, version, exposure="public"):
    lines.bind(line, "lost_card_line", version, number=None, label=line, exposure=exposure, actor=ACTOR,
               channel=CHANNEL, approval=None, now=clock, root=root)


def make(tmp_path, monkeypatch, staff=True):
    root, prompts = roots(tmp_path)
    add(root, prompts)
    publish(root, prompts, "v001")
    bind(root, "main", "v001")
    if staff:
        f = tmp_path / "staff"
        f.write_text(STAFF + "\n")
        os.chmod(f, 0o600)
        monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    else:
        monkeypatch.delenv("STAFF_TOKEN_FILE", raising=False)
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), flows_root=root,
                     prompts_root=prompts, limiter=InMemoryCallLimiter(1000, 60.0, 1000, 600.0, 100, 1000))
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), root, prompts


def pinned(app, c, line):
    call = c.post("/calls", json={"line": line}).json()
    f = app.state.calls[call["call_id"]]["flow"]
    return f["version"], f["sha256"]


def test_a_new_binding_is_adopted_on_reload_and_a_new_call_pins_it(tmp_path, monkeypatch):
    app, c, root, prompts = make(tmp_path, monkeypatch)
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    bind(root, "second", "v002")
    before = c.get("/staff/flows/adopted", headers=H).json()
    assert "second" not in before["lines"] and before["verified"] is True
    r = c.post("/staff/flows/reload", headers=H).json()
    sha = loader.sha256(store.read("lost_card_line", "v002", root))
    assert r["verified"] is True
    assert r["lines"]["second"] == {"flow": "lost_card_line", "version": "v002", "sha256": sha, "exposure": "public"}
    assert r["set_sha"] == set_sha(root) != before["set_sha"]
    assert pinned(app, c, "second") == ("v002", sha)
    assert r == c.get("/staff/flows/adopted", headers=H).json()


def test_a_rebind_is_adopted(tmp_path, monkeypatch):
    app, c, root, prompts = make(tmp_path, monkeypatch)
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    lines.rebind("lost_card_line", "v001", "v002", actor=ACTOR, channel=CHANNEL, reason="t", now=clock, root=root)
    assert c.post("/staff/flows/reload", headers=H).json()["lines"]["main"]["version"] == "v002"
    assert pinned(app, c, "main")[0] == "v002"


def test_a_corrupt_version_file_is_not_adopted_and_the_old_lines_stay(tmp_path, monkeypatch):
    app, c, root, prompts = make(tmp_path, monkeypatch)
    old = c.get("/staff/flows/adopted", headers=H).json()
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    bind(root, "second", "v002")
    (root / "lost_card_line" / "v002.yaml").write_text(EXAMPLE_V2 + "\n# tampered\n")
    r = c.post("/staff/flows/reload", headers=H).json()
    assert r["verified"] is False
    assert r["lines"] == old["lines"] and r["set_sha"] == old["set_sha"]
    assert pinned(app, c, "main") == ("v001", old["lines"]["main"]["sha256"])


def test_a_same_size_same_mtime_change_is_found_by_reload(tmp_path, monkeypatch):
    app, c, root, prompts = make(tmp_path, monkeypatch)
    c.post("/calls")  # the stat stamp is current
    v1 = root / "lost_card_line" / "v001.yaml"
    st = v1.stat()
    data = v1.read_bytes()
    v1.write_bytes(data.replace(b"lost", b"LOST", 1))
    os.utime(v1, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert v1.stat().st_size == st.st_size and v1.stat().st_mtime_ns == st.st_mtime_ns
    r = c.post("/staff/flows/reload", headers=H).json()
    assert r["verified"] is False  # the registry hash no longer matches: found by content, not by stat


def test_reload_with_nothing_changed_is_verified(tmp_path, monkeypatch):
    _, c, _, _ = make(tmp_path, monkeypatch)
    a = c.get("/staff/flows/adopted", headers=H).json()
    assert c.post("/staff/flows/reload", headers=H).json() == a


@pytest.mark.parametrize("method,path", [("post", "/staff/flows/reload"), ("get", "/staff/flows/adopted")])
def test_the_staff_token_is_required(tmp_path, monkeypatch, method, path):
    _, c, _, _ = make(tmp_path, monkeypatch)
    assert getattr(c, method)(path).status_code == 403
    assert getattr(c, method)(path, headers={"X-Staff-Token": "x" * 40}).status_code == 403


@pytest.mark.parametrize("method,path", [("post", "/staff/flows/reload"), ("get", "/staff/flows/adopted")])
def test_no_token_file_is_503(tmp_path, monkeypatch, method, path):
    _, c, _, _ = make(tmp_path, monkeypatch, staff=False)
    assert getattr(c, method)(path, headers=H).status_code == 503


def test_the_response_holds_no_secret(tmp_path, monkeypatch):
    _, c, root, _ = make(tmp_path, monkeypatch)
    body = c.post("/staff/flows/reload", headers=H).text
    assert STAFF not in body and str(root) not in body
    assert set(c.get("/staff/flows/adopted", headers=H).json()) == {"verified", "set_sha", "head", "lines", "studio_shadowed"}


def test_adopted_and_reload_say_which_studio_lines_flows_shadows(tmp_path, monkeypatch):
    app, c, _, _ = make(tmp_path, monkeypatch)
    assert c.get("/staff/flows/adopted", headers=H).json()["studio_shadowed"] == {}  # no studio store
    shadowed = {"main": "line_id", "cards": "number (main)"}
    monkeypatch.setattr(app.state.studio, "shadowed", lambda: shadowed)
    assert c.get("/staff/flows/adopted", headers=H).json()["studio_shadowed"] == shadowed
    assert c.post("/staff/flows/reload", headers=H).json()["studio_shadowed"] == shadowed


def test_every_reload_writes_one_audit_row_with_the_set_sha_prefix_and_no_token(tmp_path, monkeypatch):
    app, c, root, _ = make(tmp_path, monkeypatch)
    audit = tmp_path / "audit.jsonl"
    rows = lambda: [json.loads(x) for x in audit.read_text().splitlines() if '"reloaded"' in x] if audit.exists() else []
    for n in (1, 2):  # nothing changed between the two: still one row each
        sha = c.post("/staff/flows/reload", headers=H).json()["set_sha"]
        assert len(rows()) == n
    last = rows()[-1]
    assert (last["action"], last["outcome"], last["reason"], last["call_id"]) == ("flow_store", "reloaded", sha[:12], None)
    assert STAFF not in audit.read_text()


@pytest.mark.parametrize("when", ["during_verify", "after_load"])
def test_the_stored_hash_names_the_set_that_is_served_when_a_writer_lands_after_the_copy(tmp_path, monkeypatch, when):
    from synapse.callstate import flowsnap
    app, c, root, prompts = make(tmp_path, monkeypatch)
    flows = app.state.flows
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    old_sha, real = set_sha(root), flowsnap.load
    (root / ".lock").unlink(missing_ok=True)  # as on the ro VM mount: no lock between the reader and the host's writer

    def writer():
        w = threading.Thread(target=bind, args=(root, "late", "v002"))
        w.start()
        w.join()

    def load_with_a_writer(r, *a, **kw):  # the copy is already made; the live files change around the verify step
        if when == "during_verify":
            writer()
        snap = real(r, *a, **kw)
        if when == "after_load":
            writer()
        return snap
    monkeypatch.setattr(flowsnap, "load", load_with_a_writer)
    first = c.post("/staff/flows/reload", headers=H).json()
    monkeypatch.setattr(flowsnap, "load", real)
    assert "late" not in first["lines"] and first["set_sha"] == old_sha != set_sha(root)  # the hash names what is served
    c.post("/calls")  # the stamp changed after the attempt began: the next call finds the new set
    settle(app)
    assert "late" in c.get("/staff/flows/adopted", headers=H).json()["lines"] and flows.adopted()["set_sha"] == set_sha(root)


def test_two_calls_reloading_at_once_leave_the_newer_set_adopted(tmp_path, monkeypatch):
    from synapse.callstate import flowsnap
    app, c, root, prompts = make(tmp_path, monkeypatch)
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    flows, real = app.state.flows, flowsnap.load
    in_slow_load, release, first = threading.Event(), threading.Event(), []

    def slow_first_load(r, *a, **kw):  # the older set's load is slow, the newer one's is not
        snap = real(r, *a, **kw)
        if not first:
            first.append(1)
            in_slow_load.set()
            release.wait(10)
        return snap
    monkeypatch.setattr(flowsnap, "load", slow_first_load)
    bind(root, "one", "v002")
    t1 = threading.Thread(target=flows.check_reload)
    t1.start()
    assert in_slow_load.wait(5)
    bind(root, "two", "v002")
    t2 = threading.Thread(target=flows.check_reload)
    t2.start()
    threading.Timer(0.3, release.set).start()  # without a mutex, t2 has long finished by now
    t1.join(10)
    t2.join(10)
    assert {"one", "two"} <= set(flows.adopted()["lines"]) and flows.adopted()["set_sha"] == set_sha(root)


def test_after_a_lock_busy_the_very_next_call_adopts_the_new_set(tmp_path, monkeypatch):
    from synapse.callstate import flowsnap
    app, c, root, prompts = make(tmp_path, monkeypatch)
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    monkeypatch.setattr(flowsnap, "FLOWS_LOCK_WAIT", 0.2)
    release, t = hold_lock(root)
    try:
        os.utime(root / "registry.json", None)
        assert c.post("/calls").status_code == 200
        settle(app)
        assert app.state.flows.adopted()["verified"] is False
    finally:
        release.set()
        t.join()
    c.post("/calls")  # no file changed since: the stamp was not remembered, so this call retries
    settle(app)
    assert app.state.flows.adopted()["verified"] is True


def settle(app):
    """A call kicks a changed flow set's reload on a thread: wait for it before reading what the call-state adopted."""
    deadline = time.monotonic() + 10
    while app.state.flows._kick.locked() and time.monotonic() < deadline:
        time.sleep(0.01)


def hold_lock(root):
    from synapse.flow.lock import flow_lock
    held, release = threading.Event(), threading.Event()

    def run():
        with flow_lock(root):
            held.set()
            release.wait(30)
    t = threading.Thread(target=run)
    t.start()
    assert held.wait(5)
    return release, t


def test_a_busy_lock_does_not_stall_calls_and_the_reload_route_says_not_verified(tmp_path, monkeypatch):
    from synapse.callstate import flowsnap
    app, c, root, _ = make(tmp_path, monkeypatch)
    monkeypatch.setattr(flowsnap, "FLOWS_LOCK_WAIT", 0.3)
    old = c.get("/staff/flows/adopted", headers=H).json()
    flows, posted, order = app.state.flows, threading.Event(), []
    real_attempt = flows._attempt

    def gated(wait):  # the reload may start only once the call has returned: a call that waited for it would hold it 10 s
        order.append(posted.wait(10))
        return real_attempt(wait)
    monkeypatch.setattr(flows, "_attempt", gated)
    release, t = hold_lock(root)
    try:
        os.utime(root / "registry.json", None)  # a new stamp: the next call tries a reload
        assert c.post("/calls").status_code == 200  # served from the old set
        posted.set()
        settle(app)
        assert order == [True]  # the call returned before its reload read the flows
        assert app.state.flows.adopted()["verified"] is False
        os.utime(root / "registry.json", None)
        assert c.post("/calls").status_code == 200  # the stamp was not remembered as tried: it tries again, still busy
        settle(app)
        assert [r for r in map(json.loads, (tmp_path / "audit.jsonl").read_text().splitlines())
                if r["action"] == "flow_store" and r["reason"] == "lock busy"].__len__() == 2
        monkeypatch.setattr(flowsnap, "RELOAD_WAIT", 0.3)  # the staff's own request waits longer (30 s) than a call does
        r = c.post("/staff/flows/reload", headers=H)
        assert r.status_code == 200 and r.json()["verified"] is False and r.json()["lines"] == old["lines"]
    finally:
        release.set()
        t.join()
    assert c.post("/staff/flows/reload", headers=H).json()["verified"] is True


def test_a_json_version_is_adopted_on_reload(tmp_path, monkeypatch):
    app, c, root, prompts = make(tmp_path, monkeypatch)
    store.add_candidate("lost_card_line", loader.load_text(EXAMPLE_V2, fmt="yaml").model_dump_json(), fmt="json", actor=ACTOR,
                        channel=CHANNEL, now=clock, root=root, cat=CATALOGUE)
    assert (root / "lost_card_line" / "v002.json").is_file()
    publish(root, prompts, "v002")
    bind(root, "second", "v002")
    r = c.post("/staff/flows/reload", headers=H).json()
    assert r["verified"] is True and r["lines"]["second"]["version"] == "v002"
    assert pinned(app, c, "second")[0] == "v002"


def test_a_set_that_fails_to_verify_logs_why(tmp_path, caplog):
    from synapse.callstate import flowsnap
    root, prompts = roots(tmp_path)
    add(root, prompts)
    publish(root, prompts, "v001")
    (root / "registry.json").write_text("{")
    with caplog.at_level("WARNING", logger=flowsnap.__name__):
        assert flowsnap.load(root) is None
    assert any(r.message.startswith("flows/ not verified: FlowRegistryError") for r in caplog.records)
