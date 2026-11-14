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


def test_staff_checks_map_status_and_never_echo_the_body():
    def run(handler):
        c = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://x")
        r = preflight.Report()
        preflight.staff_live(c, "id1", r, {"X-Staff-Token": "t"})
        return r

    absent = run(lambda q: httpx.Response(404))
    assert {v for _, v, _ in absent.rows} == {"NOT YET"}
    broken = run(lambda q: httpx.Response(500, text="secret body"))
    assert {v for _, v, _ in broken.rows} == {"FAIL"} and "secret" not in broken.summary()
    leaky = run(lambda q: httpx.Response(200, json={"items": [], "transcript": [{"text": f"card {CARD}"}]}))
    assert [v for s, v, _ in leaky.rows if "masks" in s] == ["FAIL"]  # a raw card number is a FAIL
    assert [v for s, v, _ in leaky.rows if "refuses" in s] == ["FAIL", "FAIL"]  # 200 without a valid token is a FAIL


def test_feed_check_needs_every_kind_and_a_trace_key():
    def run(items):
        c = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(200, json={"items": items, "state": "ended", "ended_reason": "x"})), base_url="http://x")
        r = preflight.Report()
        preflight.staff_after_end(c, "id1", 0, r, {})
        return [v for s, v, _ in r.rows if "feed" in s]

    full = [{"id": "id1", "kind": k, "trace_id": None} for k in ("call.started", "call.step", "call.transcript", "call.ended")]
    assert run(full) == ["PASS"]
    assert run(full[:3]) == ["FAIL"]
    assert run([{k: v for k, v in e.items() if k != "trace_id"} for e in full]) == ["FAIL"]


def test_restart_starts_the_command_again_on_the_same_env(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    q, up = preflight.restart(p, [sys.executable, "-c", f"import time; time.sleep(30)"], {}, "http://127.0.0.1:9", 1)
    try:
        assert p.poll() is not None and q.poll() is None and not up  # nothing listens on port 9: the helper reports it
    finally:
        preflight.stop(q)


def test_loopback_smoke_plays_a_call_and_survives_a_restart(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = tmp_path / "staff.token"
    fd = os.open(token, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("ab" * 24)
    hdr = {"X-Staff-Token": "ab" * 24}
    env = {**os.environ, "CALLSTATE_PORT": str(port), "LIVEKIT_API_KEY": "fake-key", "STAFF_TOKEN_FILE": str(token),
           "LIVEKIT_API_SECRET": "fake-secret-" + "x" * 32, "STATE_DB": str(tmp_path / "s.db"),
           "AUDIT_LOG": str(tmp_path / "a.jsonl"), "HANDOFF_FILE": str(tmp_path / "h.json")}
    args = [sys.executable, "scripts/preflight_callstate.py"]
    p = preflight.start(args, env)
    try:
        base = f"http://127.0.0.1:{port}"
        assert preflight.wait_ready(base, 10)
        rep = preflight.Report()
        with httpx.Client(base_url=base, timeout=5) as c:
            steps = preflight.play_call(c, base, tmp_path / "h.json", rep, "ab" * 24)
            preflight.staff_after_end(c, steps["id"], steps["cursor"], rep, hdr)
        assert steps["end"] == "PASS"
        p, up = preflight.restart(p, args, env, base)
        assert up
        with httpx.Client(base_url=base, timeout=5) as c:
            d = c.get(f"/staff/calls/{steps['id']}", headers=hdr).json()
        assert d["state"] == "ended" and d["ended_reason"] is not None
        assert "FAIL" not in {v for _, v, _ in rep.rows}, rep.summary()
        assert CARD not in rep.summary()
    finally:
        preflight.stop(p)
