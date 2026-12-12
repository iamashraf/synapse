import json

import pytest

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import ACTOR, CHANNEL, EXAMPLE_V2, add, clock, publish, roots, two_published
from synapse.studio import catalogue
from synapse.flow import lock, store
from synapse.flow.store import AuditChainError, FlowRegistryError, PublishRefused
from seeded import CATALOGUE, without


@pytest.fixture
def rp(tmp_path):
    return roots(tmp_path)


def registry(root):
    return json.loads((root / "registry.json").read_text())["flows"]["lost_card_line"]["versions"]


def states(root):
    return {k: v["state"] for k, v in registry(root).items()}


def test_add_candidate_writes_next_version(rp):
    root, prompts = rp
    assert add(root, prompts).version == "v001"
    assert add(root, prompts, EXAMPLE_V2).version == "v002"
    assert (root / "lost_card_line" / "v002.yaml").read_text() == EXAMPLE_V2
    assert states(root) == {"v001": "candidate", "v002": "candidate"}


def test_add_invalid_flow_refused_and_nothing_written(rp):
    root, prompts = rp
    bad = EXAMPLE.replace("timeout: bye, max_turns: bye", "max_turns: bye")
    with pytest.raises(PublishRefused) as e:
        add(root, prompts, bad)
    assert e.value.reason == "invalid_flow"
    assert not root.exists()


def test_add_wrong_flow_name_refused(rp):
    root, prompts = rp
    with pytest.raises(PublishRefused) as e:
        store.add_candidate("other_line", EXAMPLE, fmt="yaml", actor=ACTOR, channel=CHANNEL, now=clock, root=root, cat=CATALOGUE)
    assert e.value.reason == "flow_name_mismatch" and not root.exists()


def test_version_file_is_immutable(rp):
    root, prompts = rp
    add(root, prompts)
    with pytest.raises(PublishRefused) as e:
        add(root, prompts, EXAMPLE_V2, version="v001")
    assert e.value.reason == "version_immutable"
    assert (root / "lost_card_line" / "v001.yaml").read_text() == EXAMPLE
    assert add(root, prompts, EXAMPLE, version="v001").to_state is None
    assert len(store._audit_lines(root)) == 1


def test_a_stray_file_on_disk_is_not_overwritten(rp):
    root, prompts = rp
    (root / "lost_card_line").mkdir(parents=True)
    (root / "lost_card_line" / "v001.yaml").write_text("stray")
    with pytest.raises(PublishRefused) as e:
        add(root, prompts)
    assert e.value.reason == "version_immutable"
    assert (root / "lost_card_line" / "v001.yaml").read_text() == "stray"
    assert not (root / "registry.json").exists()


def test_a_stray_file_in_the_other_format_is_refused(rp):
    root, prompts = rp
    (root / "lost_card_line").mkdir(parents=True)
    (root / "lost_card_line" / "v001.json").write_text("stray")
    with pytest.raises(PublishRefused) as e:
        add(root, prompts)  # yaml
    assert e.value.reason == "version_immutable"
    assert sorted(p.name for p in (root / "lost_card_line").iterdir()) == ["v001.json"]
    assert not (root / "registry.json").exists()


def test_publish_moves_states(rp):
    root, prompts = rp
    two_published(root, prompts)
    assert states(root) == {"v001": "retired", "v002": "active"}
    assert registry(root)["v002"]["replaced"] == "v001"
    assert registry(root)["v002"]["gate"]["ok"] is True
    assert registry(root)["v002"]["gate"]["agents"] == ["front_door", "lost_card"]


def test_publish_gate_runs_outside_the_lock_and_once(rp, monkeypatch):
    from synapse.flow import gate
    root, prompts = rp
    add(root, prompts)
    real, seen = gate.run, []
    monkeypatch.setattr(gate, "run", lambda *a, **k: (seen.append(str(root) in lock._held.__dict__.get("roots", {})),
                                                      real(*a, **k))[1])
    publish(root, prompts, "v001")
    assert seen == [False]


def test_publish_runs_the_gate_again_under_the_lock_when_the_registry_moved(rp, monkeypatch):
    from synapse.flow import gate
    root, prompts = rp
    add(root, prompts)
    real, calls = gate.run, []

    def run(*a, **k):
        calls.append(1)
        if len(calls) == 1:  # another writer touched the registry while the first gate ran
            (root / "registry.json").write_bytes((root / "registry.json").read_bytes() + b"\n")
        return real(*a, **k)

    monkeypatch.setattr(gate, "run", run)
    publish(root, prompts, "v001")
    assert len(calls) == 2 and states(root) == {"v001": "active"}


def test_publish_needs_gate_ok(rp):
    root, prompts = rp
    add(root, prompts)
    with pytest.raises(PublishRefused) as e:
        store.publish("lost_card_line", "v001", actor=ACTOR, channel=CHANNEL, approval=None, reason="ready", root=root,
                      cat=without("lost_card"))
    assert e.value.reasons[0] == "agent_not_active"
    assert states(root) == {"v001": "candidate"}


def test_publish_refuses_when_walk_fails(rp, monkeypatch):
    from synapse.flow import simulate
    root, prompts = rp
    add(root, prompts)
    real = simulate.walk
    monkeypatch.setattr(simulate, "walk", lambda d, c: simulate.WalkResult(real(d, c).edges, 0, []))
    with pytest.raises(PublishRefused) as e:
        publish(root, prompts, "v001")
    assert e.value.reasons == ("walk_failed",) and states(root) == {"v001": "candidate"}


def test_publish_refuses_a_flow_that_no_longer_validates(rp, monkeypatch):
    root, prompts = rp
    add(root, prompts)
    monkeypatch.setattr(catalogue, "READ_ONLY", catalogue.READ_ONLY | {"request_freeze", "confirm_freeze", "freeze_card"})
    with pytest.raises(PublishRefused) as e:
        publish(root, prompts, "v001")
    assert "validation_failed" in e.value.reasons


def test_publish_refuses_when_file_changed_after_add(rp):
    root, prompts = rp
    add(root, prompts)
    path = root / "lost_card_line" / "v001.yaml"
    path.write_text(path.read_text() + "# edited\n")
    with pytest.raises(PublishRefused) as e:
        publish(root, prompts, "v001")
    assert e.value.reason == "file_changed" and states(root) == {"v001": "candidate"}


def test_publish_only_a_candidate(rp):
    root, prompts = rp
    add(root, prompts)
    publish(root, prompts, "v001")
    with pytest.raises(PublishRefused) as e:
        publish(root, prompts, "v001")
    assert e.value.reason == "not_a_candidate"


def test_publish_stores_actor_channel_approval(rp):
    root, prompts = rp
    add(root, prompts)
    publish(root, prompts, "v001", approval="ticket-7")
    v = registry(root)["v001"]
    assert (v["by"], v["channel"], v["approval"]) == (ACTOR, CHANNEL, "ticket-7")
    last = json.loads(store._audit_lines(root)[-1])
    assert (last["action"], last["actor"], last["channel"]) == ("publish", ACTOR, CHANNEL)


def test_publish_refused_on_a_broken_audit_chain(rp):
    root, prompts = rp
    add(root, prompts)
    (root / "audit.jsonl").write_bytes(b"garbage\n")
    with pytest.raises(PublishRefused) as e:
        publish(root, prompts, "v001")
    assert e.value.reason == "audit_chain_broken"


def test_publish_without_an_audit_row_changes_nothing(rp, monkeypatch):
    root, prompts = rp
    add(root, prompts)
    before = (root / "registry.json").read_bytes()
    monkeypatch.setattr(store, "append_audit", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        publish(root, prompts, "v001")
    assert (root / "registry.json").read_bytes() == before


def test_load_refuses_tampered_active_file(rp):
    root, prompts = rp
    add(root, prompts)
    publish(root, prompts, "v001")
    store.load_registry(root)
    path = root / "lost_card_line" / "v001.yaml"
    path.write_text(path.read_text().replace("max_turns: 200", "max_turns: 199", 1))
    with pytest.raises(FlowRegistryError):
        store.load_registry(root)


def test_exactly_one_active(rp):
    root, prompts = rp
    two_published(root, prompts)
    assert sum(s == "active" for s in states(root).values()) == 1
    data = json.loads((root / "registry.json").read_text())
    data["flows"]["lost_card_line"]["versions"]["v001"]["state"] = "active"
    (root / "registry.json").write_text(json.dumps(data))
    with pytest.raises(FlowRegistryError):
        store.list_flows(root)


def test_registry_never_written_invalid(rp):
    root, prompts = rp
    add(root, prompts)
    before = (root / "registry.json").read_bytes()
    reg = store._read_registry(root)
    reg.flows["lost_card_line"].versions["v001"].state = "bogus"
    with pytest.raises(FlowRegistryError):
        store._commit(reg, root, lambda: None)
    assert (root / "registry.json").read_bytes() == before


def test_reject(rp):
    root, prompts = rp
    add(root, prompts)
    store.reject("lost_card_line", "v001", "not wanted", actor=ACTOR, channel=CHANNEL, now=clock, root=root)
    assert states(root) == {"v001": "rejected"}
    with pytest.raises(PublishRefused):
        publish(root, prompts, "v001")


def test_reason_must_be_one_line(rp):
    root, prompts = rp
    add(root, prompts)
    with pytest.raises(ValueError):
        store.reject("lost_card_line", "v001", "two\nlines", actor=ACTOR, channel=CHANNEL, now=clock, root=root)


def test_list_flows_shape(rp):
    root, prompts = rp
    two_published(root, prompts)
    [f] = store.list_flows(root)
    assert f["flow"] == "lost_card_line" and f["active"] == "v002"
    assert set(f["versions"][0]) == {"version", "state", "sha256", "actor", "channel", "at"}


def test_read_returns_the_document(rp):
    root, prompts = rp
    add(root, prompts)
    assert store.read("lost_card_line", "v001", root).start == "front"



def fake_lines(root, **pins):
    (root / "entrypoints.json").write_text(json.dumps({line: v for line, v in pins.items()}))

    def rebind(flow, from_version, to_version, *, actor, channel, reason, now, root, fail=False):
        lines = json.loads((root / "entrypoints.json").read_text())
        moved = [k for k, v in lines.items() if v == from_version]
        for k in moved:
            lines[k] = to_version
            store.append_audit(root, now=now, actor=actor, channel=channel, action="rebind", flow=flow,
                               version=to_version, sha256="0" * 64, reason=f"{k}: {reason}")
        (root / "entrypoints.json").write_text(json.dumps(lines))
        if fail:
            raise OSError("injected")
        return moved
    return rebind


def do_rollback(root, prompts, rebind):
    return store.rollback("lost_card_line", "bad release", actor=ACTOR, channel=CHANNEL, now=clock, root=root, rebind=rebind, cat=CATALOGUE)


def test_rollback_restores_previous(rp):
    root, prompts = rp
    two_published(root, prompts)
    do_rollback(root, prompts, None)
    assert states(root) == {"v001": "active", "v002": "rejected"}
    store.load_registry(root)


def test_rollback_rebinds_pinned_lines(rp):
    root, prompts = rp
    two_published(root, prompts)
    rebind = fake_lines(root, main="v002", vip="v002", old="v001")
    before = store.audit_count(root)
    do_rollback(root, prompts, rebind)
    assert json.loads((root / "entrypoints.json").read_text()) == {"main": "v001", "vip": "v001", "old": "v001"}
    rows = [json.loads(x) for x in store._audit_lines(root)[before:]]
    assert [r["action"] for r in rows] == ["rebind", "rebind", "rollback"]
    assert {r["reason"].split(":")[0] for r in rows[:2]} == {"main", "vip"}
    store.verify_audit(root)


def test_rollback_is_one_atomic_write(rp):
    root, prompts = rp
    two_published(root, prompts)
    rebind = fake_lines(root, main="v002", old="v001")
    reg_before, ep_before = (root / "registry.json").read_bytes(), (root / "entrypoints.json").read_bytes()
    with pytest.raises(OSError):
        do_rollback(root, prompts, lambda *a, **k: rebind(*a, **k, fail=True))
    assert (root / "registry.json").read_bytes() == reg_before
    assert (root / "entrypoints.json").read_bytes() == ep_before


def test_rollback_refuses_a_rebind_without_audit_rows(rp):
    root, prompts = rp
    two_published(root, prompts)
    fake_lines(root, main="v002")
    reg_before, ep_before = (root / "registry.json").read_bytes(), (root / "entrypoints.json").read_bytes()
    with pytest.raises(PublishRefused) as e:
        do_rollback(root, prompts, lambda *a, **k: ["main"])
    assert e.value.reason == "rebind_unaudited"
    assert (root / "registry.json").read_bytes() == reg_before
    assert (root / "entrypoints.json").read_bytes() == ep_before


def test_rollback_without_previous_refused(rp):
    root, prompts = rp
    add(root, prompts)
    publish(root, prompts, "v001")
    with pytest.raises(PublishRefused) as e:
        do_rollback(root, prompts, None)
    assert e.value.reason == "no_previous_version"


def test_rollback_target_must_still_verify(rp):
    root, prompts = rp
    two_published(root, prompts)
    path = root / "lost_card_line" / "v001.yaml"
    path.write_text(path.read_text() + "# edited\n")
    with pytest.raises(PublishRefused) as e:
        do_rollback(root, prompts, None)
    assert e.value.reason == "rollback_target_unverified" and states(root)["v002"] == "active"



def test_audit_row_per_action_with_actor_and_channel(rp):
    root, prompts = rp
    add(root, prompts)
    publish(root, prompts, "v001")
    add(root, prompts, EXAMPLE_V2)
    store.reject("lost_card_line", "v002", "no", actor="other", channel="shell", now=clock, root=root)
    rows = [json.loads(x) for x in store._audit_lines(root)]
    assert [(r["seq"], r["action"], r["actor"], r["channel"]) for r in rows] == [
        (1, "add_candidate", ACTOR, CHANNEL), (2, "publish", ACTOR, CHANNEL), (3, "add_candidate", ACTOR, CHANNEL),
        (4, "reject", "other", "shell")]
    assert set(rows[0]) == {"seq", "at", "actor", "channel", "action", "flow", "version", "sha256", "reason", "prev"}
    assert rows[0]["prev"] == "0" * 64 and rows[0]["at"] == "2026-01-02T03:04:05Z"


def test_audit_chain_verifies(rp):
    root, prompts = rp
    two_published(root, prompts)
    assert store.verify_audit(root) == store.audit_head(root)
    assert store.audit_head(root / "nowhere") == "0" * 64


def test_audit_tamper_detected(rp):
    root, prompts = rp
    two_published(root, prompts)
    path = root / "audit.jsonl"
    lines = path.read_text().splitlines()
    for i, edit in enumerate((lambda s: s.replace("publish", "reject", 1), lambda s: None)):
        mutated = list(lines)
        if edit(mutated[1]) is None:
            del mutated[1]
        else:
            mutated[1] = edit(mutated[1])
        path.write_text("\n".join(mutated) + "\n")
        with pytest.raises(AuditChainError):
            store.verify_audit(root)


def test_audit_append_only_never_rewritten(rp):
    root, prompts = rp
    add(root, prompts)
    first = (root / "audit.jsonl").read_bytes()
    publish(root, prompts, "v001")
    assert (root / "audit.jsonl").read_bytes().startswith(first)


def test_writers_take_the_flows_lock(rp, monkeypatch):
    import fcntl
    root, prompts = rp
    add(root, prompts)
    _short_lock_wait(monkeypatch)
    with open(root / ".lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(lock.LockTimeout):
            add(root, prompts, EXAMPLE_V2)
        with pytest.raises(lock.LockTimeout):
            store.reject("lost_card_line", "v001", "no", actor=ACTOR, channel=CHANNEL, now=clock, root=root)
    assert add(root, prompts, EXAMPLE_V2).version == "v002"
    assert states(root) == {"v001": "candidate", "v002": "candidate"}


def test_the_flows_lock_depth_is_per_thread(rp, monkeypatch):
    import threading
    root, prompts = rp
    add(root, prompts)
    _short_lock_wait(monkeypatch)
    held, done, out = threading.Event(), threading.Event(), []

    def holder():
        with lock.flow_lock(root):
            held.set()
            done.wait(5)

    def other():
        try:
            with lock.flow_lock(root):
                out.append("entered")
        except lock.LockTimeout:
            out.append("refused")

    t = threading.Thread(target=holder)
    t.start()
    held.wait(5)
    o = threading.Thread(target=other)
    o.start()
    o.join(5)
    done.set()
    t.join(5)
    assert out == ["refused"]


def _short_lock_wait(monkeypatch):
    real = lock._flock
    monkeypatch.setattr(lock, "_flock", lambda fd, shared, timeout: real(fd, shared, 0.1))


def test_rollback_refuses_a_version_the_engine_cannot_run(rp, monkeypatch):
    """v001 uses a `when` route (graph engine only); with FLOW_EXEC off, call-state cannot run it, so rollback must not
    make it active again."""
    import copy
    from flow_fixtures import example_data
    root, prompts = rp
    d = copy.deepcopy(example_data())
    d["schema"] = 2
    d["state"] = {"vip": {"type": "bool", "default": False}}
    d["steps"]["freeze_confirm"]["when"] = {"yes": [{"key": "vip", "to": "lost_card"}]}
    monkeypatch.setenv("FLOW_EXEC", "graph")
    add(root, prompts, json.dumps(d))
    publish(root, prompts, "v001")
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    monkeypatch.delenv("FLOW_EXEC")
    with pytest.raises(PublishRefused) as e:
        do_rollback(root, prompts, None)
    assert e.value.reason == "rollback_target_unverified" and states(root)["v002"] == "active"
