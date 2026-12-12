"""An overlay of any kind is released through the same ops as the seed agents: in dependency order, off camera, and a second
run changes nothing."""
import json
import threading
import time

import pytest

from synapse.audit.chain import Chain as FileChain
from synapse.audit.keys import KeyRing
from synapse.studio import seed
from test_studio_seed import audited, studio  # noqa: F401
from test_studio_seed_handoff import assistant, env_for

GUARD = {"name": "ov_guard", "title": "Overlay guard", "screen": "strict", "verdict_gate": "all_actions",
         "extra_masks": ["email"], "blocked_topics": ["investment_advice"], "refusal": "out_of_scope_cards",
         "max_reply_sentences": 2, "escalate_on": ["caller_asks_for_person"],
         "knowledge": {"citations": "required", "max_passages": 3}}
TOOL = {"name": "ov_profile", "impl": "ov_profile", "backend": "http", "title": "Profile",
        "config": {"min_tier": "voice_verified", "max_calls": 3},
        "http": {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/profile",
                 "result": [{"name": "name", "type": "string", "data_class": "personal"}]}}
FLOW = {"schema": 1, "flow": "ov_flow", "description": "One agent, then the end.", "start": "help",
        "steps": {"help": {"type": "agent", "agent": "ov_agent", "tools": ["ov_profile"], "max_turns": 20, "timeout_s": 600,
                           "on": {"timeout": "bye", "max_turns": "bye"}},
                  "bye": {"type": "end"}}}
BINDING = {"line": "ov_line", "label": "Overlay line", "number": None, "flow": "ov_flow", "exposure": "test_only"}


def agent_body() -> dict:
    d = json.load(open(seed.SEED_ROOT / "agent" / "general_help.json"))
    return {**d, "name": "ov_agent", "title": "Overlay agent", "guardrail": "ov_guard", "grants": ["ov_profile"],
            "scenarios": d["scenarios"][:2]}


def bodies() -> dict:
    return {"tool": {"ov_profile": TOOL}, "guardrail": {"ov_guard": GUARD}, "agent": {"ov_agent": agent_body()},
            "flow": {"ov_flow": FLOW}, "binding": {"ov_line": BINDING}}


def run(studio, b):
    studio.agent_eval = True
    return seed.seed_overlay(studio, b, wait=lambda s, n, v: seed.wait_gate(s, n, v, sleep=lambda _: assistant(s)))


def test_every_kind_goes_live_in_order(studio):
    out = run(studio, bodies())
    assert out == {"tool/ov_profile": "v001", "guardrail/ov_guard": "v001", "ov_agent": "v001", "flow/ov_flow": "v001",
                   "binding/ov_line": "v001"}
    for kind, name in (("tool", "ov_profile"), ("guardrail", "ov_guard"), ("agent", "ov_agent"), ("flow", "ov_flow"),
                       ("binding", "ov_line")):
        v = studio.store.active_version(kind, name)
        assert v is not None and v.created_by == "seed"
    assert studio.store.active_version("binding", "ov_line").body["version"] == "v001"  # filled from the live flow
    live = [ref.split("@")[0] for a, ref in audited(studio) if a == "studio.activate"]
    assert live == ["block:ov_profile", "block:ov_guard", "block:ov_agent", "flow:ov_flow", "binding:ov_line"]


def test_a_second_run_changes_nothing(studio):
    run(studio, bodies())
    before = audited(studio)
    assert set(run(studio, bodies()).values()) == {None}
    assert audited(studio) == before


def test_a_bad_body_names_the_object(studio):
    with pytest.raises(ValueError, match="guardrail/ov_guard: screen"):
        run(studio, {"guardrail": {"ov_guard": {**GUARD, "screen": "lax"}}})
    with pytest.raises(RuntimeError, match="flow/ov_flow"):
        run(studio, {"flow": {"ov_flow": {**FLOW, "start": "ghost"}}})


def test_the_overlay_folder_is_read_by_kind(tmp_path):
    for kind, objs in bodies().items():
        (tmp_path / kind).mkdir()
        for n, b in objs.items():
            (tmp_path / kind / f"{n}.json").write_text(json.dumps(b))
    got = seed.overlay_bodies(tmp_path)
    assert {k: set(v) for k, v in got.items()} == {k: set(v) for k, v in bodies().items()}
    with pytest.raises(FileNotFoundError):
        seed.overlay_bodies(tmp_path / "none")


def test_inline_bodies_in_a_request_are_released_by_the_service(tmp_path, studio, capsys):
    env = env_for(tmp_path)
    held = FileChain("studio", tmp_path / "audit", KeyRing(tmp_path / "keys"))
    held.open()
    studio.agent_eval = True
    stop = threading.Event()

    def worker():
        while not stop.is_set():
            assistant(studio)
            time.sleep(0.05)

    for target, args in ((seed.serve, (studio, tmp_path, stop, 0.05)), (worker, ())):
        threading.Thread(target=target, args=args, daemon=True).start()
    try:
        stdin = __import__("io").StringIO(json.dumps(bodies()))
        assert seed.main(env, ["--stdin"], stdin) == 0
    finally:
        stop.set()
        held.close()
    out = capsys.readouterr().out
    assert "tool/ov_profile: v001" in out and "binding/ov_line: v001" in out and "ov_agent: v001" in out
    assert studio.store.active_version("flow", "ov_flow") is not None  # not the SEED_ROOT agents
    assert studio.store.active_version("agent", "lost_card") is None


def draft_body() -> dict:
    return {**agent_body(), "name": "ov_draft", "scenarios": []}


def test_a_draft_only_object_is_created_after_the_releases_and_never_submitted(studio):
    b = {**bodies(), "drafts": {"agent": {"ov_draft": draft_body()}}}
    out = run(studio, b)
    assert out["ov_draft"] == "draft"
    d = studio.store.get_draft("agent", "ov_draft")
    assert d is not None
    assert studio.store.latest_version("agent", "ov_draft") is None
    assert [ref for a, ref in audited(studio) if a == "studio.activate"][-1].startswith("binding:")


def test_a_draft_is_left_alone_when_the_name_has_a_draft_or_a_version(studio):
    b = {"drafts": {"agent": {"ov_draft": draft_body()}}}
    run(studio, b)
    rev = studio.store.get_draft("agent", "ov_draft").rev
    assert run(studio, b) == {"ov_draft": None} and studio.store.get_draft("agent", "ov_draft").rev == rev
    run(studio, {"guardrail": {"ov_guard": GUARD}, "tool": {"ov_profile": TOOL}, "agent": {"ov_agent": agent_body()}})
    assert run(studio, {"drafts": {"agent": {"ov_agent": agent_body()}}}) == {"ov_agent": None}  # a released name


def test_the_folder_reads_draft_files_and_the_shipped_draft_parses(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "ov_draft.draft.json").write_text(json.dumps(draft_body()))
    got = seed.overlay_bodies(tmp_path)
    assert list(got) == ["drafts"] and set(got["drafts"]["agent"]) == {"ov_draft"}
    root = seed.SEED_ROOT.parent / "slates"
    shipped = seed.overlay_bodies(root / "release-gates-and-audit")
    assert shipped["drafts"]["agent"]["rates_helper"]["scenarios"] == [] and set(shipped["tool"]) == {"exchange_rate_lookup"}
    assert "agent" not in shipped
    base = seed.overlay_bodies(root / "_base")
    assert set(base) == {"tool", "agent", "flow", "binding"} and len(base["tool"]) == 6
    assert base["binding"]["mcp_demo"]["number"] is None


def test_drafts_in_a_stdin_payload_reach_the_service(tmp_path, studio):
    env = env_for(tmp_path)
    raw = {"drafts": {"agent": {"ov_draft": draft_body()}}}
    import io
    held = FileChain("studio", tmp_path / "audit", KeyRing(tmp_path / "keys"))
    held.open()
    stop = threading.Event()
    threading.Thread(target=seed.serve, args=(studio, tmp_path, stop, 0.05), daemon=True).start()
    try:
        assert seed.main(env, ["--stdin"], io.StringIO(json.dumps(raw))) == 0
    finally:
        stop.set()
        held.close()
    assert studio.store.get_draft("agent", "ov_draft") is not None and studio.store.latest_version("agent", "ov_draft") is None
