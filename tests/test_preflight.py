import json
import os
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import httpx

from scripts import preflight
from scripts.preflight_callstate import FakeDispatcher

CARD = "4111111111111111"  # the planted fake card number


def client_for(status):
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, text="secret body")), base_url="http://x")


def test_probe_maps_status_to_a_verdict():
    got = {s: preflight.probe(client_for(s), "GET", "/staff/calls")[0] for s in (200, 204, 404, 405, 500, 403)}
    assert got == {200: "PASS", 204: "PASS", 404: "NOT YET", 405: "NOT YET", 500: "FAIL", 403: "FAIL"}


def test_probe_never_returns_the_body():
    assert "secret" not in repr(preflight.probe(client_for(500), "GET", "/x"))


def test_workspace_modes_and_cleanup():
    with preflight.workspace() as w:
        root = w.root
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
        for f in (w.staff_token, w.handoff):
            assert stat.S_IMODE(f.stat().st_mode) == 0o600
        assert len(w.staff_token.read_text().strip()) == 48
    assert not root.exists()


def test_workspace_keep_leaves_it():
    with preflight.workspace(keep=True) as w:
        root = w.root
    assert root.exists()
    import shutil
    shutil.rmtree(root)


def test_summary_has_no_secret():
    password, token = preflight.new_password("preflight-x"), "t" * 48
    r = preflight.Report()
    r.add("log in", "PASS", f"card {preflight.mask(CARD)}")
    r.add("end", "FAIL", "status 500")
    out = r.summary()
    assert "PASS" in out and "FAIL" in out and r.exit_code() == 1
    assert CARD not in out and password not in out and token not in out
    assert preflight.mask(CARD) != CARD


def test_password_passes_the_console_rule():
    from synapse.console.users import check_password_rule
    check_password_rule("preflight-x", preflight.new_password("preflight-x"))


def test_fake_dispatcher_writes_the_handoff_file(tmp_path):
    f = tmp_path / "h.json"
    d = FakeDispatcher(f)
    d.dispatch("agent", "call-1", json.dumps({"call_id": "abc", "worker_token": "w"}))
    assert json.loads(f.read_text()) == {"call_id": "abc", "worker_token": "w"}
    assert d.calls[0][:2] == ("agent", "call-1")
    assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_loopback_smoke_plays_a_call(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "CALLSTATE_PORT": str(port), "LIVEKIT_API_KEY": "fake-key",
           "LIVEKIT_API_SECRET": "fake-secret-" + "x" * 32, "STATE_DB": str(tmp_path / "s.db"),
           "AUDIT_LOG": str(tmp_path / "a.jsonl"), "HANDOFF_FILE": str(tmp_path / "h.json")}
    p = subprocess.Popen([sys.executable, "scripts/preflight_callstate.py"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = f"http://127.0.0.1:{port}"
        assert preflight.wait_ready(base, 10)
        with httpx.Client(base_url=base) as c:
            steps = preflight.play_call(c, base, tmp_path / "h.json", preflight.Report())
        assert steps["end"] == "PASS"
    finally:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
