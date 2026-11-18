import json

import pytest

from flow_registry_fixtures import ACTOR, CHANNEL, EXAMPLE_V2, add, clock, publish, roots, two_published
from synapse.flow import lines, lock, store
from synapse.flow.lines import LineUnavailable


@pytest.fixture
def rp(tmp_path):
    return roots(tmp_path)


def bind(root, line="main", version="v001", *, number=None, label="Main line", exposure="public"):
    return lines.bind(line, "lost_card_line", version, number=number, label=label, exposure=exposure, actor=ACTOR,
                      channel=CHANNEL, approval=None, now=clock, root=root)


def pins(root):
    return {k: v["version"] for k, v in json.loads((root / "entrypoints.json").read_text())["lines"].items()}


def one_published(root, prompts):
    add(root, prompts)
    publish(root, prompts, "v001")


def test_bind_requires_existing_version(rp):
    root, prompts = rp
    two_published(root, prompts)
    with pytest.raises(ValueError):
        bind(root, version="v009")
    with pytest.raises(ValueError):
        lines.bind("main", "no_such_flow", "v001", number=None, label="x", exposure="public", actor=ACTOR,
                   channel=CHANNEL, approval=None, now=clock, root=root)


def test_bind_candidate_refused(rp):
    root, prompts = rp
    add(root, prompts)
    with pytest.raises(ValueError, match="candidate"):
        bind(root)
    assert not (root / "entrypoints.json").exists()


def test_bind_rejected_refused(rp):
    root, prompts = rp
    two_published(root, prompts)
    store.rollback("lost_card_line", "bad", actor=ACTOR, channel=CHANNEL, now=clock, root=root, prompts_root=prompts)
    with pytest.raises(ValueError, match="rejected"):
        bind(root, version="v002")


def test_bind_a_retired_version_is_allowed(rp):
    root, prompts = rp
    two_published(root, prompts)
    bind(root, version="v001")
    assert pins(root) == {"main": "v001"}


def test_bind_writes_an_audit_row(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root)
    row = json.loads(store._audit_lines(root)[-1])
    assert (row["action"], row["flow"], row["version"], row["actor"], row["channel"]) == (
        "bind", "lost_card_line", "v001", ACTOR, CHANNEL)
    assert "main" in row["reason"]
    store.verify_audit(root)


def test_bind_with_a_failing_audit_changes_nothing(rp, monkeypatch):
    root, prompts = rp
    one_published(root, prompts)
    monkeypatch.setattr(store, "append_audit", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        bind(root)
    assert not (root / "entrypoints.json").exists()


def test_number_unique(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root, number="+441234567")
    with pytest.raises(ValueError, match="number"):
        bind(root, line="second", number="+441234567")
    bind(root, line="main", number="+441234567")  # a line may keep its own number


@pytest.mark.parametrize("number", ["12", "+1234567890123456", "abc123", "+44 1234", "+4412345\n", ""])
def test_bad_number_refused(rp, number):
    root, prompts = rp
    one_published(root, prompts)
    with pytest.raises(ValueError):
        bind(root, number=number)


@pytest.mark.parametrize("line", ["Main", "1main", "a" * 25, "ma-in", "main\n"])
def test_bad_line_id_refused(rp, line):
    root, prompts = rp
    one_published(root, prompts)
    with pytest.raises(ValueError):
        bind(root, line=line)


def test_bad_exposure_and_label_refused(rp):
    root, prompts = rp
    one_published(root, prompts)
    with pytest.raises(ValueError):
        bind(root, exposure="private")
    with pytest.raises(ValueError):
        bind(root, label="two\nlines")


def test_resolve_default_line(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root)
    got = lines.resolve_line(None, root=root, prompts_root=prompts)
    assert (got.line, got.flow, got.version) == ("main", "lost_card_line", "v001")
    assert got.sha256 == store._read_registry(root).flows["lost_card_line"].versions["v001"].sha256
    assert got.doc.start == "front"


def test_resolve_reads_pinned_version_not_active(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root)
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    got = lines.resolve_line("main", root=root, prompts_root=prompts)
    assert got.version == "v001" and "(v2)" not in got.doc.description


def test_resolve_unknown_unbound_and_test_only_give_one_message(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root)
    bind(root, line="lab", exposure="test_only")
    messages = set()
    for line in ("nope", "lab"):
        with pytest.raises(LineUnavailable) as e:
            lines.resolve_line(line, root=root, prompts_root=prompts)
        messages.add(str(e.value))
    lines.unbind("main", actor=ACTOR, channel=CHANNEL, approval=None, now=clock, root=root)
    for line in ("main", None):  # unbound, and the default line unbound
        with pytest.raises(LineUnavailable) as e:
            lines.resolve_line(line, root=root, prompts_root=prompts)
        messages.add(str(e.value))
    assert len(messages) == 1


def test_resolve_with_no_entry_points_file(rp):
    root, prompts = rp
    with pytest.raises(LineUnavailable):
        lines.resolve_line(None, root=root, prompts_root=prompts)


def test_test_only_line_resolves_with_test_flag(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root, line="lab", exposure="test_only")
    assert lines.resolve_line("lab", test=True, root=root, prompts_root=prompts).line == "lab"


def test_resolve_refuses_a_tampered_pinned_file(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root)
    path = root / "lost_card_line" / "v001.yaml"
    path.write_text(path.read_text() + "# edited\n")
    with pytest.raises(store.FlowRegistryError):
        lines.resolve_line("main", root=root, prompts_root=prompts)


def test_resolve_refuses_a_pinned_flow_that_no_longer_validates(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root)
    (prompts / "lost_card" / "v001.md").unlink()
    with pytest.raises(store.FlowRegistryError):
        lines.resolve_line("main", root=root, prompts_root=prompts)


def test_line_for_number(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root, number="+441234567")
    bind(root, line="lab", number="+449999999", exposure="test_only")
    assert lines.line_for_number("+441234567", root) == "main"
    assert lines.line_for_number("+440000000", root) is None
    assert lines.line_for_number("+449999999", root) is None  # a test-only line is never reached by phone


def test_list_lines_shape(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root, number="+441234567")
    assert lines.list_lines(root) == [{"id": "main", "label": "Main line", "number": "+441234567",
                                       "flow": "lost_card_line", "version": "v001", "exposure": "public"}]
    assert lines.list_lines(root / "nowhere") == []


def test_rebind_moves_only_lines_pinned_to_the_version(rp):
    root, prompts = rp
    two_published(root, prompts)
    bind(root, line="a", version="v002")
    bind(root, line="b", version="v002")
    bind(root, line="c", version="v001")
    before = store.audit_count(root)
    moved = lines.rebind("lost_card_line", "v002", "v001", actor=ACTOR, channel=CHANNEL, reason="why", now=clock,
                         root=root)
    assert sorted(moved) == ["a", "b"] and pins(root) == {"a": "v001", "b": "v001", "c": "v001"}
    rows = [json.loads(x) for x in store._audit_lines(root)[before:]]
    assert [r["action"] for r in rows] == ["rebind", "rebind"]
    store.verify_audit(root)


def test_rebind_refuses_a_candidate_target(rp):
    root, prompts = rp
    two_published(root, prompts)
    bind(root, line="a", version="v002")
    add(root, prompts, EXAMPLE_V2.replace("(v2)", "(v3)"))
    with pytest.raises(ValueError):
        lines.rebind("lost_card_line", "v002", "v003", actor=ACTOR, channel=CHANNEL, reason="x", now=clock, root=root)
    assert pins(root) == {"a": "v002"}


def test_publish_alone_changes_no_line(rp):
    root, prompts = rp
    one_published(root, prompts)
    bind(root)
    before = (root / "entrypoints.json").read_bytes()
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    assert (root / "entrypoints.json").read_bytes() == before


def test_rollback_rebinds_through_the_real_lines(rp):
    root, prompts = rp
    two_published(root, prompts)
    bind(root, line="a", version="v002")
    bind(root, line="b", version="v001")
    store.rollback("lost_card_line", "bad", actor=ACTOR, channel=CHANNEL, now=clock, root=root, prompts_root=prompts)
    assert pins(root) == {"a": "v001", "b": "v001"}
    assert [json.loads(x)["action"] for x in store._audit_lines(root)[-2:]] == ["rebind", "rollback"]
    assert lines.resolve_line("a", root=root, prompts_root=prompts).version == "v001"


@pytest.mark.parametrize("op", ["publish", "rollback", "bind", "unbind", "rebind"])
def test_every_registry_and_line_writer_refuses_while_another_writer_holds_the_flows_lock(rp, monkeypatch, op):
    import fcntl
    root, prompts = rp
    two_published(root, prompts)
    _short_lock_wait(monkeypatch)
    calls = {
        "publish": lambda: publish(root, prompts, "v001"),
        "rollback": lambda: store.rollback("lost_card_line", "bad", actor=ACTOR, channel=CHANNEL, now=clock, root=root,
                                           prompts_root=prompts),
        "bind": lambda: bind(root),
        "unbind": lambda: lines.unbind("main", actor=ACTOR, channel=CHANNEL, now=clock, root=root),
        "rebind": lambda: lines.rebind("lost_card_line", "v002", "v001", actor=ACTOR, channel=CHANNEL, reason="x", now=clock,
                                       root=root),
    }
    with open(root / ".lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(lock.LockTimeout):
            calls[op]()


def _short_lock_wait(monkeypatch):
    real = lock._flock
    monkeypatch.setattr(lock, "_flock", lambda fd, shared, timeout: real(fd, shared, 0.1))


@pytest.mark.parametrize("raw,want", [
    ("+15550100", "15550100"),
    ("++15550100", "15550100"),
    ("15550100", "15550100"),
    ("+-15550100", "-15550100"),  # only leading plus signs go; a junk char stops the strip
    (" 15550100", " 15550100"),   # leading space is kept, not stripped
    (" +15550100", " +15550100"),
])
def test_norm_strips_only_leading_plus(raw, want):
    assert lines.norm(raw) == want
