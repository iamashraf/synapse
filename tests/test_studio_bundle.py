import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from test_studio_activeset import guardrail as _guardrail
from test_studio_activeset import policy
from test_studio_agent import body as agent_body

from synapse.audit.keys import KeyRing, keygen
from synapse.studio import bundle as B
from seeded import activeset as seeded_activeset  # the built-in tools and the seed agents
from synapse.studio.blocks.common import canonical_json, dump, version_sha
from synapse.studio.bundle import BundleError, Expected, read_bundle, reconcile, write_bundle
from synapse.guard.floor import REFUSALS
from synapse.studio.store import Store

def guardrail():
    return _guardrail().model_copy(update={"refusal": sorted(REFUSALS)[0]})


NOW = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)
A = seeded_activeset()
EXPECT = Expected(A.catalogue_sha256, A.floor_sha256, A.packs_sha256)
OK_FLOW = lambda doc, a: []  # noqa: E731


class Env:
    def __init__(self, tmp_path):
        self.store, self.root = Store(tmp_path / "s.db"), tmp_path / "pub"
        self.kdir = tmp_path / "keys"
        keygen(self.kdir)
        self.keys = KeyRing(self.kdir)

    def put(self, kind, name, body, *, locks=None, state="active"):
        v = self.store.add_version(kind, name, body, parent=None, locks=locks, compiled_sha256=None, actor="adm-0101")
        return self.store.set_state(kind, name, v.version, state, None) if state != "candidate" else v

    def bump(self):
        self.store.meta_incr("desired_seq")

    def write(self):
        return write_bundle(self.store, self.root, self.keys, now=NOW)

    def read(self, **kw):
        return read_bundle(self.root, self.keys, expect=EXPECT, **kw)

    def current_dir(self):
        return self.root / (self.root / "CURRENT").read_text().split()[0]


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    e.put("guardrail", "g_one", dump(guardrail()))
    e.put("policy", "p_one", dump(policy()))
    e.bump()
    return e


def code(fn):
    with pytest.raises(BundleError) as e:
        fn()
    return e.value.code


def test_write_then_read_round_trip(env):
    m = env.write()
    vb = env.read()
    assert vb.manifest == m and m.seq == 1 and m.kid == "k0001"
    assert set(vb.activeset.guardrails) == {"g_one"} and set(vb.activeset.policies) == {"p_one"}
    assert set(vb.activeset.tools) == set(A.tools)  # the built-in ToolDefs come from code, not the bundle
    assert vb.flows == {} and vb.bindings == {} and (env.current_dir() / "bindings.json").read_text() == "{}"
    assert (env.root / "CURRENT").read_text() == "bundle-000001 1\n"
    assert env.store.meta_get("published_seq") == "1"


def test_manifest_mac_checked(env):
    env.write()
    p = env.current_dir() / "manifest.json"
    p.write_text(p.read_text().replace('"seq":1', '"seq":2'))
    assert code(env.read) == "manifest_mac"


def test_file_hash_checked(env):
    env.write()
    f = env.current_dir() / "blocks/guardrail/g_one/v001.json"
    f.write_bytes(f.read_bytes() + b" ")
    assert code(env.read) == "file_hash"


def test_extra_file_refused(env):
    env.write()
    (env.current_dir() / "blocks/evil.json").write_text("{}")
    assert code(env.read) == "extra_file"


def test_missing_current_refused(env):
    assert code(env.read) == "current_missing"
    env.write()
    (env.root / "CURRENT").write_text("nonsense\n")
    assert code(env.read) == "current_missing"


def test_stale_image_when_catalogue_hash_differs(env):
    env.write()
    assert code(lambda: read_bundle(env.root, env.keys, expect=Expected("0" * 64, A.floor_sha256, A.packs_sha256))) == "stale_image"


def test_a_stored_block_that_no_longer_validates_drops_only_itself(env):
    env.put("tool", "t_bad", {"name": "t_bad", "impl": "no_such_impl", "title": "x", "config": {"min_tier": "anonymous", "max_calls": 1}})
    env.bump()
    env.write()
    vb = env.read()
    assert vb.dropped == {"tool/t_bad/v001": "body_invalid"} and "t_bad" not in vb.activeset.tools
    assert set(vb.activeset.guardrails) == {"g_one"} and set(vb.activeset.policies) == {"p_one"}


def remac(env, path, data):
    """Replace one bundled file and sign the manifest again: what only a key holder could do."""
    d = env.current_dir()
    (d / path).write_bytes(data)
    m = json.loads((d / "manifest.json").read_bytes())
    m["files"][path] = hashlib.sha256(data).hexdigest()
    m["mac"] = B._mac(env.keys.key(m["kid"]), m)
    (d / "manifest.json").write_bytes(B.canonical_json(m))


def test_a_bad_tool_override_takes_its_name_away_and_cascades_to_the_lines_on_it(env):
    """A tightened list_cards that fails its check must not fall back to the looser built-in: the name is gone, so the agent
    granting it, the flow locking that agent and the line on that flow all drop, each with its reason. Another line serves."""
    env.put("tool", "list_cards", {"name": "list_cards", "impl": "list_cards", "title": "x",
                                   "config": {"min_tier": "strong_verified", "max_calls": 20}})  # cap_above_impl
    a = env.put("agent", "card_replacement", agent_body())
    env.put("flow", "f_agent", {"nodes": []}, locks=locks_for(a, "agent:card_replacement"))
    env.put("flow", "f_plain", {"nodes": []}, locks={})
    bind(env, "line_agent", "f_agent")
    bind(env, "line_plain", "f_plain")
    env.bump()
    env.write()
    vb = env.read(validate_flow_body=OK_FLOW, verify_locks=OK_FLOW)
    assert "list_cards" not in vb.activeset.tools and vb.activeset.agents == {}
    assert set(vb.flows) == {("f_plain", "v001")} and set(vb.bindings) == {"line_plain"}
    assert vb.dropped == {"tool/list_cards/v001": "body_invalid (cap_above_impl)",
                          "agent/card_replacement/v001": "body_invalid (grant_companion_missing, grant_tool_unknown)",
                          "flow/f_agent/v001": "lock_unresolved", "binding/line_agent": "flow_dropped"}


def test_a_guardrail_that_does_not_load_drops_only_itself(env):
    env.put("guardrail", "g_two", {"nope": 1})
    env.bump()
    env.write()
    vb = env.read()
    assert vb.dropped == {"guardrail/g_two/v001": "body_invalid"} and set(vb.activeset.guardrails) == {"g_one"}


@pytest.mark.parametrize("kind", ["guardrail", "policy", "template"])
def test_a_guardrail_policy_or_template_that_fails_its_check_drops_with_the_flows_that_lock_it(env, monkeypatch, kind):
    monkeypatch.setattr(B, "validate_guardrail", lambda g: ["bad"] if g.name == "g_two" else [])
    monkeypatch.setattr(B, "validate_policy_def", lambda p: ["bad"] if p.name == "p_two" else [])
    bodies = {"guardrail": dump(guardrail().model_copy(update={"name": "g_two"})),
              "policy": dump(policy().model_copy(update={"name": "p_two"})),
              "template": {"name": "t_two", "title": "A block", "kind": "confirmed_action", "params": {  # a tool no catalogue has
                  "agent": "lost_card", "tool": "close_account", "entry_line": "GREETING", "max_turns": 50, "timeout_s": 600}}}
    name = {"guardrail": "g_two", "policy": "p_two", "template": "t_two"}[kind]
    v = env.put(kind, name, bodies[kind])
    env.put("flow", "f_one", {"nodes": []}, locks=locks_for(v, f"{kind}:{name}"))
    env.bump()
    env.write()
    vb = env.read(validate_flow_body=OK_FLOW, verify_locks=OK_FLOW)
    why = "body_invalid (tool_unknown)" if kind == "template" else "body_invalid (bad)"
    assert vb.dropped == {f"{kind}/{name}/v001": why, "flow/f_one/v001": "lock_unresolved"}
    assert set(vb.activeset.guardrails) == {"g_one"} and set(vb.activeset.policies) == {"p_one"} and not vb.activeset.templates


def test_a_bad_built_in_override_drops_a_real_flow_that_uses_the_tool(env):
    """With the real flow check: the example flow's lost_card step uses list_cards; the bad override takes the name away."""
    from flow_fixtures import example_data
    from synapse.callstate.studiosnap import flow_check
    from synapse.prompts.registry import PROMPTS_ROOT
    from seeded import SEED
    from synapse.studio.seed import seed_bodies
    for name, body in seed_bodies(SEED).items():  # the agents the flow names
        env.put("agent", name, body)
    env.put("flow", "f_one", json.loads(json.dumps(example_data())), locks={})
    env.bump()
    env.write()
    check = flow_check(PROMPTS_ROOT)
    assert env.read(validate_flow_body=check, verify_locks=B.locks_check).dropped == {}
    env.put("tool", "list_cards", {"name": "list_cards", "impl": "list_cards", "title": "x",
                                   "config": {"min_tier": "strong_verified", "max_calls": 20}})
    env.bump()
    env.write()
    vb = env.read(validate_flow_body=check, verify_locks=B.locks_check)
    assert vb.flows == {} and vb.dropped["tool/list_cards/v001"] == "body_invalid (cap_above_impl)"
    assert "unknown_tool" in vb.dropped["flow/f_one/v001"]  # and lost_card, which grants the tool, is dropped too


def test_a_bundled_file_that_is_not_json_still_refuses_the_whole_bundle(env):
    env.write()
    remac(env, "blocks/guardrail/g_one/v001.json", b"{not json")
    assert code(env.read) == "body_invalid"


def test_kill_switch_and_disabled_in_manifest(env):
    env.store.meta_set("kill_switch", "1")
    env.store.set_disabled("policy", "p_one", "v001")
    env.bump()
    m = env.write()
    assert m.kill_switch is True and m.disabled == ("policy/p_one/v001",)
    assert env.read().disabled == frozenset({"policy/p_one/v001"})


def test_bundle_never_contains_drafts_or_candidates(env):
    env.store.create_draft("policy", "p_draft", dump(policy()), actor="adm-0101")
    env.put("policy", "p_cand", dump(policy()), state="candidate")
    env.put("policy", "p_old", dump(policy()), state="retired")
    env.bump()
    m = env.write()
    assert sorted(m.files) == ["bindings.json", "blocks/guardrail/g_one/v001.json", "blocks/policy/p_one/v001.json"]


def locks_for(v, key):
    return {key: {"version": v.version, "sha256": v.sha256}}


def test_bundle_contains_locked_versions_of_active_flows(env):
    old = env.put("policy", "p_two", dump(policy()), state="retired")  # a locked version that is no longer active
    env.put("flow", "f_one", {"nodes": []}, locks=locks_for(old, "policy:p_two"))
    env.bump()
    env.write()
    vb = env.read(validate_flow_body=OK_FLOW, verify_locks=OK_FLOW)
    assert "policy/p_two/v001" not in vb.activeset.policies and "p_two" not in vb.activeset.policies
    assert ("f_one", "v001") in vb.flows and vb.flows[("f_one", "v001")].locks == locks_for(old, "policy:p_two")
    assert (env.current_dir() / "blocks/policy/p_two/v001.json").exists()
    assert (env.current_dir() / "flows/f_one/v001.locks.json").exists()


def test_flow_without_injected_validator_is_refused(env):
    env.put("flow", "f_one", {"nodes": []}, locks={})
    env.bump()
    env.write()
    assert code(env.read) == "flow_unchecked"


def test_unresolved_lock_drops_the_flow_at_read(env):
    env.put("flow", "f_one", {"nodes": []}, locks={"policy:p_one": {"version": "v001", "sha256": "0" * 64}})
    env.bump()
    env.write()  # a row from before the check no longer stops publishing; the reader drops that flow alone
    assert env.read(validate_flow_body=OK_FLOW, verify_locks=OK_FLOW).dropped == {"flow/f_one/v001": "lock_unresolved"}
    # a signed bundle whose locks file names another sha: the reader refuses on its own
    env.store.set_state("flow", "f_one", "v001", "retired", "superseded")
    ok = env.put("flow", "f_two", {"nodes": []}, locks=locks_for(env.store.get_version("policy", "p_one", "v001"), "policy:p_one"))
    env.bump()
    env.write()
    d = env.current_dir()
    bad = json.dumps({"policy:p_one": {"version": "v001", "sha256": "0" * 64}}, separators=(",", ":")).encode()
    (d / "flows/f_two/v001.locks.json").write_bytes(bad)
    m = json.loads((d / "manifest.json").read_bytes())
    m["files"]["flows/f_two/v001.locks.json"] = hashlib.sha256(bad).hexdigest()
    m["mac"] = B._mac(env.keys.key(m["kid"]), m)
    (d / "manifest.json").write_bytes(B.canonical_json(m))
    vb = env.read(validate_flow_body=OK_FLOW, verify_locks=OK_FLOW)
    assert ok and vb.dropped == {"flow/f_two/v001": "lock_unresolved"} and vb.flows == {}


@pytest.mark.parametrize("kind", ["flow", "binding"])
def test_a_flow_or_binding_lock_does_not_stop_publishing_and_the_reader_drops_the_flow(env, kind):
    other = env.put(kind, "x_one", {"nodes": []}, locks={})
    env.put("flow", "f_one", {"nodes": []}, locks=locks_for(other, f"{kind}:x_one"))
    env.bump()
    env.write()
    assert env.read(validate_flow_body=OK_FLOW, verify_locks=OK_FLOW).dropped["flow/f_one/v001"] == "lock_unresolved"


def test_kill_switch_survives_a_bundle_whose_bodies_fail_to_load(env):
    env.store.meta_set("kill_switch", "1")
    env.bump()
    env.write()
    remac(env, "blocks/guardrail/g_one/v001.json", b"{not json")
    with pytest.raises(BundleError) as e:
        env.read()
    assert e.value.code == "body_invalid" and e.value.kill is True and e.value.manifest.kill_switch is True


def test_the_publisher_checks_its_own_output_and_keeps_current_when_the_reader_would_refuse_it(env):
    env.write()
    env.put("flow", "f_one", {"nodes": []}, locks={})
    env.bump()

    def refuses(doc, aset):
        raise BundleError("flow_unchecked")
    with pytest.raises(BundleError) as e:
        reconcile(env.store, env.root, env.keys, now=NOW, check=(refuses, B.locks_check))
    assert e.value.code == "flow_unchecked" and env.read().manifest.seq == 1 and env.store.meta_get("published_seq") == "1"


def test_the_publisher_publishes_a_bundle_with_drops_and_logs_them(env, caplog):
    env.put("tool", "t_bad", {"name": "t_bad", "impl": "no_such_impl", "title": "x", "config": {"min_tier": "anonymous", "max_calls": 1}})
    env.bump()
    assert reconcile(env.store, env.root, env.keys, now=NOW, check=(OK_FLOW, B.locks_check)).seq == 2
    assert "studio bundle seq 2 drops: tool/t_bad/v001 body_invalid" in caplog.text


def test_a_failed_read_without_a_verified_manifest_does_not_claim_kill(env):
    env.write()
    p = env.current_dir() / "manifest.json"
    p.write_text(p.read_text().replace('"seq":1', '"seq":2'))
    with pytest.raises(BundleError) as e:
        env.read()
    assert e.value.code == "manifest_mac" and e.value.manifest is None and e.value.kill is False


def test_flow_validator_issue_drops_that_flow_with_its_issue_codes(env):
    env.put("flow", "f_one", {"nodes": []}, locks={})
    env.bump()
    env.write()
    vb = env.read(validate_flow_body=lambda d, a: ["bad"], verify_locks=OK_FLOW)
    assert vb.flows == {} and vb.dropped == {"flow/f_one/v001": "body_invalid (bad)"}


def bind(env, line, flow, number=None):
    env.put("binding", line, {"line": line, "label": "x", "number": number, "flow": flow, "version": "v001", "exposure": "public"})


def test_one_bad_flow_drops_only_its_own_lines(env):
    env.put("flow", "f_bad", {"nodes": ["bad"]}, locks={})
    env.put("flow", "f_good", {"nodes": []}, locks={})
    bind(env, "line_bad", "f_bad")
    bind(env, "line_good", "f_good")
    env.bump()
    env.write()
    vb = env.read(validate_flow_body=lambda d, a: ["unknown_line"] if d["nodes"] else [], verify_locks=OK_FLOW)
    assert set(vb.flows) == {("f_good", "v001")} and set(vb.bindings) == {"line_good"}
    assert vb.dropped == {"flow/f_bad/v001": "body_invalid (unknown_line)", "binding/line_bad": "flow_dropped"}


def test_a_number_on_two_lines_drops_the_later_line_not_the_bundle(env):
    env.put("flow", "f_one", {"nodes": []}, locks={})
    bind(env, "b_line", "f_one", "+15550000009")
    bind(env, "a_line", "f_one", "15550000009")
    env.bump()
    env.write()
    vb = env.read(validate_flow_body=OK_FLOW, verify_locks=OK_FLOW)
    assert set(vb.bindings) == {"a_line"} and vb.dropped == {"binding/b_line": "number_clash (a_line)"}


def test_call_state_audits_and_shows_the_dropped_flows(env):
    from synapse.callstate.studiosnap import StudioSnapshot
    from synapse.prompts.registry import PROMPTS_ROOT
    env.put("flow", "f_bad", {"nodes": []}, locks={})
    bind(env, "line_bad", "f_bad")
    env.bump()
    env.write()
    rows = []
    snap = StudioSnapshot(env.root, env.kdir, prompts_root=PROMPTS_ROOT, audit=lambda *r: rows.append(r))
    a = snap.adopted()
    assert a["seq"] == 2 and a["lines"] == {} and a["refused"] is None
    assert a["dropped"] == {"flow/f_bad/v001": "body_invalid (flow_format)", "binding/line_bad": "flow_dropped"}
    assert ("studio_store", "dropped", "binding/line_bad flow_dropped; flow/f_bad/v001 body_invalid (flow_format)") in rows


def test_reconcile_publishes_when_behind_and_noop_when_current(env):
    assert reconcile(env.store, env.root, env.keys, now=NOW).seq == 1
    assert reconcile(env.store, env.root, env.keys, now=NOW) is None
    env.bump()
    assert reconcile(env.store, env.root, env.keys, now=NOW).seq == 2


def test_reconcile_after_failed_write_catches_up(env, monkeypatch):
    real = B._fsync_dir
    monkeypatch.setattr(B, "_fsync_dir", lambda p: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        reconcile(env.store, env.root, env.keys, now=NOW)
    assert env.store.meta_get("published_seq") in (None, "0") and not (env.root / "CURRENT").exists()
    monkeypatch.setattr(B, "_fsync_dir", real)
    assert reconcile(env.store, env.root, env.keys, now=NOW).seq == 1
    assert env.read().manifest.seq == 1


def test_crash_before_pointer_leaves_old_bundle(env, monkeypatch):
    env.write()
    env.bump()
    real = os.replace

    def boom(src, dst):
        if Path(dst).name == "CURRENT":
            raise OSError("crash")
        return real(src, dst)

    monkeypatch.setattr(B.os, "replace", boom)
    with pytest.raises(OSError):
        env.write()
    assert env.read().manifest.seq == 1 and env.store.meta_get("published_seq") == "1"
    monkeypatch.undo()
    assert reconcile(env.store, env.root, env.keys, now=NOW).seq == 2 and env.read().manifest.seq == 2


def test_pointer_swap_is_atomic(env):
    env.write()
    stop, errors, seen = threading.Event(), [], set()

    def reader():
        while not stop.is_set():
            try:
                seen.add(env.read().manifest.seq)
            except Exception as e:  # noqa: BLE001
                errors.append(e)

    t = threading.Thread(target=reader)
    t.start()
    for _ in range(50):
        env.bump()
        env.write()
    stop.set()
    t.join()
    assert errors == [] and max(seen) <= 51 and seen


def test_a_second_writer_waits_for_the_first_and_times_out_with_a_clear_error(env, monkeypatch):
    inside, go, real = threading.Event(), threading.Event(), B._publish

    def held(*a):
        inside.set()
        assert go.wait(10)
        return real(*a)

    monkeypatch.setattr(B, "_publish", held)
    t = threading.Thread(target=env.write)
    t.start()
    assert inside.wait(10)
    assert code(lambda: write_bundle(env.store, env.root, env.keys, now=NOW, lock_timeout=0.1)) == "publish_locked"
    go.set()
    t.join()
    monkeypatch.undo()
    assert env.read().generation == 1
    assert write_bundle(env.store, env.root, env.keys, now=NOW, lock_timeout=0.1).seq == 1  # the lock was released


def test_concurrent_writers_serialise_and_every_pointer_swap_gets_its_own_generation(env):
    errors = []

    def writer():
        try:
            for _ in range(10):
                env.bump()  # a write at an already published seq is a no-op now
                write_bundle(env.store, env.root, env.keys, now=NOW, lock_timeout=60)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=writer) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errors == [] and env.read().generation >= 2
    assert not [p for p in env.root.iterdir() if p.name.startswith(".tmp-current")]


def test_a_pointer_older_than_one_already_seen_is_refused(env):
    env.write()
    env.bump()
    env.write()
    assert env.read().generation == 2 and env.read(min_generation=2).manifest.seq == 2
    assert code(lambda: env.read(min_generation=3)) == "pointer_stale"
    (env.root / "CURRENT").write_text("bundle-000001 1\n")  # an older pointer swapped back in
    assert code(lambda: env.read(min_generation=2)) == "pointer_stale"


def test_a_pointer_naming_a_bundle_of_another_seq_is_refused(env):
    env.write()
    os.rename(env.root / "bundle-000001", env.root / "bundle-000009")
    (env.root / "CURRENT").write_text("bundle-000009 5\n")
    assert code(env.read) == "pointer_inconsistent"
    (env.root / "CURRENT").write_text("bundle-000009\n")  # no generation at all
    assert code(env.read) == "current_missing"


def test_only_five_bundles_kept_and_only_ours_removed(env):
    (env.root).mkdir(exist_ok=True)
    (env.root / "bundle-unrelated-dir").mkdir()
    (env.root / "bundle-000000").mkdir()  # looks like ours by name but has no manifest: not ours
    for _ in range(8):
        env.bump()
        env.write()
    mine = sorted(p.name for p in env.root.glob("bundle-0000??") if (p / "manifest.json").exists())
    assert mine == [f"bundle-{n:06d}" for n in range(5, 10)]
    assert (env.root / "bundle-unrelated-dir").exists() and (env.root / "bundle-000000").exists()


def test_key_rotation_old_bundle_still_verifies(env):
    old = env.write()
    keygen(env.kdir)
    env.keys.reload()
    env.bump()
    new = env.write()
    assert (old.kid, new.kid) == ("k0001", "k0002") and env.read().manifest.kid == "k0002"
    # an old bundle signed with k0001 still verifies with the rotated ring
    (env.root / "CURRENT").write_text("bundle-000001 1\n")
    assert env.read().manifest.kid == "k0001"


def test_key_file_mode_checked(env):
    os.chmod(env.kdir / "k0001.key", 0o644)
    with pytest.raises(ValueError):
        KeyRing(env.kdir)


def test_sha_in_lock_matches_version_sha(env):
    v = env.store.get_version("policy", "p_one", "v001")
    assert v.sha256 == version_sha(v.body, None)


def test_a_second_write_at_the_same_seq_leaves_the_current_directory_readable(env):
    env.write()
    d = env.current_dir()
    env.store.meta_set("published_seq", "0")  # as if the meta write was lost after the pointer swap
    env.write()
    assert env.current_dir() == d and env.read().manifest.seq == 1


def test_a_crash_between_clearing_and_renaming_never_leaves_current_dangling(env, monkeypatch):
    env.write()
    env.store.meta_set("published_seq", "0")
    real = os.rename
    monkeypatch.setattr(B.os, "rename", lambda s, d: (_ for _ in ()).throw(OSError("crash")) if Path(d).name == "bundle-000001" else real(s, d))
    try:
        env.write()
    except OSError:
        pass
    assert env.read().manifest.seq == 1


def test_an_unparsable_current_is_republished_by_reconcile(env):
    reconcile(env.store, env.root, env.keys, now=NOW)
    (env.root / "CURRENT").write_text("bundle-000001\n")  # the old format: no generation
    assert reconcile(env.store, env.root, env.keys, now=NOW).seq == 1 and env.read().manifest.seq == 1


@pytest.mark.parametrize("damage", ["delete", "directory"])
def test_kill_survives_a_listed_body_file_that_cannot_be_read(env, damage):
    env.store.meta_set("kill_switch", "1")
    env.bump()
    env.write()
    f = env.current_dir() / "blocks/policy/p_one/v001.json"
    f.unlink()
    if damage == "directory":
        f.mkdir()
    (env.root / "KILL").unlink()  # only the manifest carried on the error can say kill now
    with pytest.raises(BundleError) as e:
        env.read()
    assert e.value.kill is True and e.value.manifest is not None and e.value.manifest.kill_switch is True


def _killed(env):
    env.store.meta_set("kill_switch", "1")
    env.bump()
    env.write()


def test_read_kill_does_not_depend_on_current(env):
    _killed(env)
    (env.root / "CURRENT").unlink()
    assert B.read_kill(env.root, env.keys) is True
    assert pytest.raises(BundleError, env.read).value.code == "current_missing"
    assert pytest.raises(BundleError, env.read).value.kill is True
    (env.root / "CURRENT").write_text("garbage")
    assert B.read_kill(env.root, env.keys) is True and pytest.raises(BundleError, env.read).value.kill is True
    (env.root / "CURRENT").write_text("bundle-000002\n")  # an old-format pointer
    assert B.read_kill(env.root, env.keys) is True and pytest.raises(BundleError, env.read).value.kill is True


def test_read_kill_does_not_depend_on_the_manifest_or_the_generation(env):
    _killed(env)
    e = pytest.raises(BundleError, env.read, min_generation=99).value
    assert e.code == "pointer_stale" and e.kill is True
    (env.current_dir() / "manifest.json").unlink()
    assert B.read_kill(env.root, env.keys) is True and pytest.raises(BundleError, env.read).value.kill is True


def test_the_kill_record_wins_over_a_manifest_that_says_kill_off(env):
    env.write()
    assert env.read().kill is False
    B._write_kill(env.root, env.keys, True, 1)  # the record is newer than the bundle
    assert env.read().kill is True and env.read().manifest.kill_switch is False


def test_a_tampered_or_unknown_kill_record_is_none(env, tmp_path):
    _killed(env)
    p = env.root / "KILL"
    p.write_text(p.read_text().replace("true", "false"))
    assert B.read_kill(env.root, env.keys) is None
    p.write_text("not json")
    assert B.read_kill(env.root, env.keys) is None
    p.unlink()
    assert B.read_kill(env.root, env.keys) is None


def test_the_kill_record_is_verified_against_every_ring_key_not_only_its_kid(env):
    _killed(env)
    rec = json.loads((env.root / "KILL").read_text())
    rec["kid"] = "k0099"  # a kid the ring does not hold; the MAC is made under k0001
    rec["mac"] = B._kill_mac(env.keys.key("k0001"), rec)
    (env.root / "KILL").write_text(json.dumps(rec))
    assert B.read_kill(env.root, env.keys) is True
    rec["mac"] = B._kill_mac(b"x" * 32, rec)  # no ring key verifies it
    (env.root / "KILL").write_text(json.dumps(rec))
    assert B.read_kill(env.root, env.keys) is None


def test_the_kill_record_follows_the_switch_off_and_on(env):
    _killed(env)
    env.store.meta_set("kill_switch", "0")
    env.bump()
    env.write()
    assert B.read_kill(env.root, env.keys) is False
    _killed(env)
    assert B.read_kill(env.root, env.keys) is True


def test_a_bundle_build_failure_still_lands_the_kill_record(env, monkeypatch):
    env.store.meta_set("kill_switch", "1")
    env.bump()
    real = B._write_file

    def flaky(p, data):
        if ".tmp-bundle" in str(p):
            raise OSError("disk")
        real(p, data)

    monkeypatch.setattr(B, "_write_file", flaky)
    with pytest.raises(OSError):
        env.write()
    assert B.read_kill(env.root, env.keys) is True


def test_reconcile_rewrites_a_stale_kill_record_when_the_bundle_is_current(env):
    env.write()
    assert B.read_kill(env.root, env.keys) is False
    env.store.meta_set("kill_switch", "1")
    (env.root / "KILL").unlink()
    assert reconcile(env.store, env.root, env.keys, now=NOW) is None
    assert B.read_kill(env.root, env.keys) is True


def test_an_agent_below_its_tool_tier_is_dropped_by_the_reader_unless_marked_for_regate(env):
    a = env.put("agent", "card_replacement", agent_body(entry_tier="unverified", guardrail="g_one"))
    env.bump()
    env.write()
    assert env.read().dropped == {"agent/card_replacement/v001": "body_invalid (entry_tier_below_grants, grant_entry_tier_below_tool)"}  # never tolerated
    env.store.set_regate("agent", "card_replacement", a.version, True)
    env.bump()
    env.write()
    assert "agent/card_replacement/v001" not in env.read().manifest.active and env.read().activeset.agents == {}
    env.store.set_regate("agent", "card_replacement", a.version, False)  # a passed gate clears it
    env.bump()
    env.write()
    assert env.read().dropped == {"agent/card_replacement/v001": "body_invalid (entry_tier_below_grants, grant_entry_tier_below_tool)"}


def test_flagged_agent_and_flow_are_absent_and_the_rest_of_the_bundle_reads_clean(env):
    ok = env.put("agent", "card_replacement", agent_body())
    other = env.put("agent", "other_agent", agent_body(name="other_agent", routing={
        "menu": "balance questions", "intents_yes": ["what is my balance", "how much money", "balance please",
                                                      "account balance", "show my balance"],
        "intents_no": ["lost my card", "stolen card", "change address"], "queue": "cards_q"}))
    f = env.put("flow", "f_one", {"nodes": []}, locks=locks_for(ok, "agent:card_replacement"))
    env.bump()
    env.write()
    assert env.read(validate_flow_body=OK_FLOW, verify_locks=OK_FLOW).activeset.agents.keys() == {"card_replacement", "other_agent"}
    for v in (ok, f):
        env.store.set_regate(v.kind, v.name, v.version, True)
    env.bump()
    env.write()
    vb = env.read(validate_flow_body=OK_FLOW, verify_locks=OK_FLOW)
    assert vb.activeset.agents.keys() == {"other_agent"} and vb.flows == {}
    assert "flow/f_one/v001" not in vb.manifest.active and other.version == "v001"


def _kill_rec(env, kill, seq):
    B._write_kill(env.root, env.keys, kill, seq)


def test_an_older_genuine_kill_off_over_a_newer_kill_on_is_a_replay(env):
    wm = B.Watermark()
    _killed(env)  # seq 2, kill on
    assert B.read_kill(env.root, env.keys, wm) is True and (wm.seq, wm.kill_seen) == (2, True)
    _kill_rec(env, False, 1)  # a genuine record from before, put back over it
    assert B.read_kill(env.root, env.keys) is False  # without a watermark nothing notices
    assert B.read_kill(env.root, env.keys, wm) is True  # replay: ignored, and the seen kill stands
    assert env.read(watermark=wm).kill is True


def test_a_deleted_kill_reads_as_kill_only_after_a_kill_was_seen(env):
    _killed(env)
    (env.root / "KILL").unlink()
    assert B.read_kill(env.root, env.keys, B.Watermark()) is None and env.read(watermark=B.Watermark()).kill is True  # manifest says kill
    env.store.meta_set("kill_switch", "0")
    env.bump()
    env.write()
    wm = B.Watermark(kill_seen=True)
    (env.root / "KILL").unlink()
    assert env.read(watermark=wm).kill is True
    assert env.read().kill is False and env.read(watermark=B.Watermark()).kill is False  # no kill_seen: unchanged


def test_a_manifest_older_than_the_watermark_is_refused_and_carries_kill(env):
    _killed(env)
    e = pytest.raises(BundleError, env.read, watermark=B.Watermark(manifest_seq=5)).value
    assert e.code == "pointer_stale" and e.kill is True
    wm = B.Watermark()
    env.read(watermark=wm)
    assert (wm.seq, wm.manifest_seq) == (2, 2)


def test_an_unreadable_manifest_is_current_missing_and_keeps_the_kill_record(env):
    _killed(env)
    m = env.current_dir() / "manifest.json"
    m.chmod(0)
    try:
        e = pytest.raises(BundleError, env.read).value
    finally:
        m.chmod(0o644)
    assert e.code == "current_missing" and e.kill is True


def test_reconcile_waits_for_the_publisher_lock_only_as_long_as_the_caller_allows(env, clock_bound):
    import fcntl
    env.write()
    (env.root / "KILL").unlink()
    with open(env.root / ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        t = time.monotonic()
        assert code(lambda: reconcile(env.store, env.root, env.keys, now=NOW, lock_timeout=0.1)) == "publish_locked"
    assert not clock_bound or time.monotonic() - t < 5


def test_a_publish_removes_stale_tmp_and_old_bundle_leftovers(env):
    env.write()
    stale = [env.root / ".tmp-kill-x", env.root / ".tmp-current-x", env.root / ".old-bundle-x"]
    stale[0].write_text("k")
    stale[1].write_text("c")
    stale[2].mkdir()
    (stale[2] / "f").write_text("f")
    for p in stale:
        os.utime(p, (1, 1))
    env.bump()
    env.write()
    assert not any(p.exists() for p in stale)


def test_a_publish_removes_a_crash_leftover_tmp_bundle(env):
    env.write()
    stale = env.root / ".tmp-bundle-x"
    (stale / "blocks").mkdir(parents=True)
    os.utime(stale, (1, 1))
    env.bump()
    env.write()
    assert not stale.exists()


def test_the_kill_record_is_written_from_one_snapshot_of_seq_and_value(env, monkeypatch):
    env.write()
    (env.root / "KILL").unlink()
    real_tx, real_get, state, reads = env.store.transaction, env.store.meta_get, {"in": False}, []

    def tx(fn):
        state["in"] = True
        try:
            return real_tx(fn)
        finally:
            state["in"] = False

    def get(key):
        reads.append((key, state["in"]))
        return real_get(key)

    monkeypatch.setattr(env.store, "transaction", tx)
    monkeypatch.setattr(env.store, "meta_get", get)
    reconcile(env.store, env.root, env.keys, now=NOW)
    assert ("kill_switch", True) in reads and ("kill_switch", False) not in reads[reads.index(("kill_switch", True)):]
    assert [r for r in reads if r[0] == "kill_switch" and not r[1]] == []


def test_an_equal_seq_kill_record_with_another_value_is_suspect(env):
    wm = B.Watermark()
    _kill_rec(env, True, 2)
    assert B.read_kill(env.root, env.keys, wm) is True
    _kill_rec(env, False, 2)  # genuine MAC, same seq, other value
    assert B.read_kill(env.root, env.keys, wm) is True
    assert B.read_kill(env.root, env.keys) is False
    fresh = B.Watermark()
    _kill_rec(env, False, 2)
    assert B.read_kill(env.root, env.keys, fresh) is False
    _kill_rec(env, True, 2)
    assert B.read_kill(env.root, env.keys, fresh) is None  # nothing killed was seen: no claim either way


def test_a_kill_record_whose_mac_lacks_the_domain_prefix_does_not_verify(env):
    import hashlib
    import hmac
    rec = {"kill": True, "seq": 5, "kid": env.keys.current_kid}
    rec["mac"] = hmac.new(env.keys.key(rec["kid"]), canonical_json({k: rec[k] for k in ("kill", "seq", "kid")}),
                          hashlib.sha256).hexdigest()
    env.root.mkdir(parents=True, exist_ok=True)
    (env.root / "KILL").write_bytes(canonical_json(rec))
    assert B.read_kill(env.root, env.keys) is None
    B._write_kill(env.root, env.keys, True, 5)
    assert B.read_kill(env.root, env.keys) is True  # the same record with the prefix does verify


def test_a_second_publisher_at_an_already_published_seq_rewrites_nothing(env):
    started, out = threading.Event(), []

    def second():
        started.set()
        out.append(env.write())

    env.root.mkdir(parents=True)
    with B._publisher_lock(env.root, 10):
        t = threading.Thread(target=second)
        t.start()
        assert started.wait(10)
        first = B._publish(env.store, env.root, env.keys, NOW)  # the first publisher finishes under the lock
    t.join(10)
    assert out == [first] and (env.root / "CURRENT").read_text() == "bundle-000001 1\n"  # no second pointer swap


def test_a_leftover_final_dir_that_current_does_not_name_is_replaced_by_the_fresh_bundle(env):
    env.write()
    (env.current_dir() / "stale.txt").write_text("x")
    (env.root / "CURRENT").unlink()
    env.store.meta_set("published_seq", "0")
    env.write()
    assert env.read().manifest.seq == 1 and not (env.current_dir() / "stale.txt").exists()
    assert not [p for p in env.root.iterdir() if p.name.startswith((".old-bundle-", ".tmp-bundle-"))]


def test_an_active_agent_whose_policy_scope_excludes_it_is_not_dropped_from_the_bundle(env):
    """The scope check is publish-time. A live agent with such a policy never had it apply; deploy must not drop it."""
    p = policy()
    env.put("policy", "p_two", dump(p.model_copy(update={"name": "p_two", "scope": p.scope.model_copy(update={"agents": ["other_agent"]})})))
    env.put("agent", "card_replacement", agent_body(policies=["p_one", "p_two"]))
    env.bump()
    env.write()
    vb = env.read()
    assert "card_replacement" in vb.activeset.agents and not any(k.startswith("agent/") for k in vb.dropped)
