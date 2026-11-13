"""Call-state pins a flow to each call from a verified in-memory copy of flows/ (Task 7a)."""
import json
import sys

import pytest
from fastapi.testclient import TestClient

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import ACTOR, CHANNEL, add, clock, publish, roots
from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.flow import lines, loader, store

ORIGIN = "http://127.0.0.1:8800"
OTHER = EXAMPLE.replace("flow: lost_card_line", "flow: other_line").replace("entry_line: GREETING", "entry_line: BACK_AT_MENU")


class Dispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, agent_name, room, metadata):
        self.calls.append(room)


def bind(root, line, flow, version, exposure="public"):
    lines.bind(line, flow, version, number=None, label=line, exposure=exposure, actor=ACTOR, channel=CHANNEL,
               approval=None, now=clock, root=root)


@pytest.fixture
def fl(tmp_path):
    """A flows root with lost_card_line v001 (line main) and other_line v001 (line other), and its prompts root."""
    root, prompts = roots(tmp_path)
    add(root, prompts)
    publish(root, prompts, "v001")
    bind(root, "main", "lost_card_line", "v001")
    store.add_candidate("other_line", OTHER, fmt="yaml", actor=ACTOR, channel=CHANNEL, now=clock, root=root, prompts_root=prompts)
    store.publish("other_line", "v001", actor=ACTOR, channel=CHANNEL, approval=None, reason="ready", now=clock, root=root,
                  prompts_root=prompts)
    bind(root, "other", "other_line", "v001")
    return root, prompts, tmp_path


def make(fl, **kw):
    root, prompts, tmp = fl
    disp = Dispatcher()
    kw.setdefault("limiter", InMemoryCallLimiter(1000, 60.0, 1000, 1800.0, 100, 1000, 600.0))  # many calls, one client
    app = create_app(dispatcher=disp, audit_path=str(tmp / "audit.jsonl"), flows_root=root, prompts_root=prompts, **kw)
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), disp


def pinned(app, call):
    return app.state.calls[call["call_id"]]["flow"]


def audit_rows(fl):
    return [json.loads(x) for x in (fl[2] / "audit.jsonl").read_text().splitlines()]


def test_post_calls_without_body_pins_default_line(fl):
    app, c, disp = make(fl)
    call = c.post("/calls").json()
    f = pinned(app, call)
    assert (f["line"], f["name"], f["version"]) == ("main", "lost_card_line", "v001")
    assert f["sha256"] == loader.sha256(store.read("lost_card_line", "v001", fl[0]))
    assert f["pos"]["step"] == "front" and f["trace"][0]["event"] == "start"
    assert len(disp.calls) == 1


def test_post_calls_with_entry_pins_that_line(fl):
    app, c, _ = make(fl)
    f = pinned(app, c.post("/calls", json={"entry": "other"}).json())
    assert (f["line"], f["name"]) == ("other", "other_line")


@pytest.mark.parametrize("body", [{"entry": "nope"}, {"entry": "hidden"}, {"entry": "hidden", "test": True}])
def test_unknown_unbound_test_only_entry_same_503(fl, body):
    bind(fl[0], "hidden", "lost_card_line", "v001", exposure="test_only")
    app, c, disp = make(fl)
    r = c.post("/calls", json=body)
    assert (r.status_code, r.json()) == (503, {"detail": "line unavailable"})
    assert disp.calls == []
    assert ("flow", "refused", "line unavailable") in [(a["action"], a["outcome"], a["reason"]) for a in audit_rows(fl)]


def test_test_line_needs_env_flag(fl, monkeypatch):
    bind(fl[0], "hidden", "lost_card_line", "v001", exposure="test_only")
    monkeypatch.setenv("CALL_ALLOW_TEST_LINES", "1")
    app, c, _ = make(fl)
    assert c.post("/calls", json={"entry": "hidden", "test": True}).status_code == 200
    assert c.post("/calls", json={"entry": "hidden"}).status_code == 503  # the call must ask for it


def test_malformed_entry_is_a_422(fl):
    _, c, _ = make(fl)
    assert c.post("/calls", json={"entry": "Not A Line!"}).status_code == 422


def test_client_cannot_send_flow_or_version(fl):
    # unknown keys are ignored (as test_create_call_ignores_a_body_that_names_a_room_an_agent_and_attributes needs),
    # so a flow or version in the body decides nothing
    app, c, _ = make(fl)
    f = pinned(app, c.post("/calls", json={"flow": "other_line", "version": "v009", "sha256": "0" * 64}).json())
    assert (f["name"], f["version"]) == ("lost_card_line", "v001")


def test_refused_call_dispatches_no_worker_and_releases_the_slot(fl):
    limiter = InMemoryCallLimiter(20, 60.0, 1, 1800.0, 100, 3, 600.0)  # one line only
    app, c, disp = make(fl, limiter=limiter)
    assert c.post("/calls", json={"entry": "nope"}).status_code == 503
    assert disp.calls == []
    assert c.post("/calls").status_code == 200  # the one line was not left held by the refusal


def test_pinned_flow_survives_publish_rebind_and_rollback(fl):
    root, prompts, _ = fl
    app, c, _ = make(fl)
    call = c.post("/calls").json()
    before = json.dumps(pinned(app, call), sort_keys=True)
    add(root, prompts, EXAMPLE.replace("Front door, then the lost-card team.", "Front door (v2)."))
    publish(root, prompts, "v002")
    lines.rebind("lost_card_line", "v001", "v002", actor=ACTOR, channel=CHANNEL, reason="go", now=clock, root=root)
    store.rollback("lost_card_line", "back", actor=ACTOR, channel=CHANNEL, now=clock, root=root, prompts_root=prompts)
    c.post("/calls")  # a new call reloads the snapshot
    assert json.dumps(pinned(app, call), sort_keys=True) == before


def test_two_lines_two_flows(fl):
    app, c, _ = make(fl)
    a, b = pinned(app, c.post("/calls").json()), pinned(app, c.post("/calls", json={"entry": "other"}).json())
    assert a["name"] != b["name"] and a["sha256"] != b["sha256"]
    assert a["doc"]["steps"]["front"]["entry_line"] == "GREETING" and b["doc"]["steps"]["front"]["entry_line"] == "BACK_AT_MENU"


def test_edited_flow_file_keeps_verified_snapshot_and_audits(fl):
    root = fl[0]
    app, c, _ = make(fl)
    first = pinned(app, c.post("/calls").json())
    path = root / "lost_card_line" / "v001.yaml"
    path.write_text(path.read_text().replace("max_turns: 200", "max_turns: 201"))  # edited after publish
    second = pinned(app, c.post("/calls").json())
    assert (second["version"], second["sha256"]) == (first["version"], first["sha256"])  # the last verified copy of v001
    assert ("flow_store", "refused", "integrity") in [(a["action"], a["outcome"], a["reason"]) for a in audit_rows(fl)]


def test_never_serves_a_different_version_on_failure(fl):
    root, prompts, _ = fl
    add(root, prompts, EXAMPLE.replace("Front door, then the lost-card team.", "Front door (v2)."))
    publish(root, prompts, "v002")  # v001 is retired, v002 active; main stays pinned to v001
    app, c, _ = make(fl)
    path = root / "lost_card_line" / "v001.yaml"
    path.write_text(path.read_text() + "\n# tampered\n")
    for _ in range(3):
        assert pinned(app, c.post("/calls").json())["version"] == "v001"


def test_snapshot_reload_swaps_only_when_whole_set_verifies(fl):
    root, prompts, _ = fl
    app, c, _ = make(fl)
    assert pinned(app, c.post("/calls").json())["version"] == "v001"
    add(root, prompts, EXAMPLE.replace("Front door, then the lost-card team.", "Front door (v2)."))
    publish(root, prompts, "v002")
    lines.rebind("lost_card_line", "v001", "v002", actor=ACTOR, channel=CHANNEL, reason="go", now=clock, root=root)
    assert pinned(app, c.post("/calls").json())["version"] == "v002"  # a verified change is taken
    path = root / "lost_card_line" / "v002.yaml"
    path.write_text(path.read_text().replace("max_turns: 200", "max_turns: 7"))
    assert pinned(app, c.post("/calls").json())["version"] == "v002"  # a bad one is not
    assert pinned(app, c.post("/calls").json())["sha256"] == app.state.flows.snapshot.lines["main"][1].sha256


def test_cold_start_with_bad_flow_gives_503(fl):
    root = fl[0]
    path = root / "lost_card_line" / "v001.yaml"
    path.write_text(path.read_text().replace("max_turns: 200", "max_turns: 7"))
    app, c, disp = make(fl)
    assert c.post("/calls").status_code == 503 and disp.calls == []
    path.write_text(path.read_text().replace("max_turns: 7", "max_turns: 200"))  # fixed on disk: the next call recovers
    assert c.post("/calls").status_code == 200


def test_no_per_call_disk_read(fl):
    app, c, _ = make(fl)
    c.post("/calls")  # the first call flushes the load row
    root, hits, on = str(fl[0]), [], [True]

    def hook(event, args):
        if on[0] and event == "open" and str(args[0]).startswith(root):
            hits.append(args[0])

    sys.addaudithook(hook)
    try:
        for _ in range(20):
            assert c.post("/calls").status_code == 200
        assert hits == []
        (fl[0] / "registry.json").read_bytes()  # control: the hook does see a read of the flows
        assert len(hits) == 1
    finally:
        on[0] = False


def test_snapshot_load_audits_chain_head(fl):
    app, c, _ = make(fl)
    c.post("/calls")
    rows = [a for a in audit_rows(fl) if a["action"] == "flow_store"]
    assert [(r["outcome"], r["reason"]) for r in rows] == [("loaded", store.audit_head(fl[0]))]


def test_flow_part_is_stored_with_the_call(fl):
    app, c, _ = make(fl)
    call = c.post("/calls").json()
    app2, c2, _ = make(fl)  # a restart on the same state file
    assert app2.state.calls[call["call_id"]]["flow"]["sha256"] == pinned(app, call)["sha256"]
