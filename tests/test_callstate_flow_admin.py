"""Publish-to-call: POST /staff/flows/reload and GET /staff/flows/adopted (build group D)."""
import json
import os
import shutil

import pytest
from fastapi.testclient import TestClient

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import ACTOR, CHANNEL, EXAMPLE_V2, add, clock, publish, roots
from synapse.callstate.app import create_app
from synapse.callstate.flowsnap import set_sha
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.flow import lines, loader, store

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
                     prompts_root=prompts, limiter=InMemoryCallLimiter(1000, 60.0, 1000, 1800.0, 100, 1000, 600.0))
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
    assert set(c.get("/staff/flows/adopted", headers=H).json()) == {"verified", "set_sha", "head", "lines"}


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
