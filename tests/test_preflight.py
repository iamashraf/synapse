import threading
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from scripts import preflight
from synapse import seedfile
from scripts.preflight_callstate import FakeDispatcher

CARD = "4111111111111111"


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
    assert [v for s, v, _ in leaky.rows if "masks" in s] == ["FAIL"]
    assert [v for s, v, _ in leaky.rows if "refuses" in s] == ["FAIL", "FAIL"]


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
        assert p.poll() is not None and q.poll() is None and not up
    finally:
        preflight.stop(q)


@pytest.mark.load_sensitive  # boots the call-state process and waits for it against a deadline
def test_loopback_smoke_plays_a_call_and_survives_a_restart(tmp_path, monkeypatch):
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
           "AUDIT_LOG": str(tmp_path / "a.jsonl"), "HANDOFF_FILE": str(tmp_path / "h.json"),
           "FLOWS_ROOT": str(tmp_path / "flows"), "SYNAPSE_DEMO_SEED": "1"}
    shutil.copytree(Path(__file__).resolve().parent.parent / "flows", tmp_path / "flows")
    args = [sys.executable, "scripts/preflight_callstate.py"]
    p = preflight.start(args, env)
    try:
        base = f"http://127.0.0.1:{port}"
        assert preflight.wait_ready(base, 10)
        assert preflight.seed_bank(tmp_path / "s.db", tmp_path / "bank.env") == 0
        bank = {(k, n): v for k, n, v in seedfile.read_section(tmp_path / "bank.env", "bank")}
        monkeypatch.setattr(preflight, "PIN", bank[("pin", "C1001")])
        monkeypatch.setattr(preflight, "LAST4", bank[("debit-last4", "C1001")])
        rep = preflight.Report()
        with httpx.Client(base_url=base, timeout=5) as c:
            steps = preflight.play_call(c, base, tmp_path / "h.json", rep, "ab" * 24)
            preflight.staff_after_end(c, steps["id"], steps["cursor"], rep, hdr)
        assert steps["end"] == "PASS"
        assert steps["flow_step"] == "lost_card" and steps["end_at"] > 0
        p, up = preflight.restart(p, args, env, base)
        assert up
        with httpx.Client(base_url=base, timeout=5) as c:
            d = c.get(f"/staff/calls/{steps['id']}", headers=hdr).json()
        assert d["state"] == "ended" and d["ended_reason"] is not None
        assert "FAIL" not in {v for _, v, _ in rep.rows}, rep.summary()
        assert CARD not in rep.summary()
    finally:
        preflight.stop(p)


from scripts import preflight_wire as pw  # noqa: E402

CID = "a" * 32


def test_parse_sse_multiline_data_and_reset():
    lines = ["event: call.step", "id: 7", 'data: {"a":', 'data: 1}', "", ": keepalive", "event: reset", "data: {}", ""]
    assert list(pw.parse_sse(lines)) == [("call.step", "7", {"a": 1}), ("reset", "", {})]


def test_parse_sse_drops_bad_json_and_incomplete_event():
    assert list(pw.parse_sse(["event: x", "data: {nope", "", "event: y", "data: {}"])) == []


def test_file_names_are_validated(tmp_path):
    w = pw.Wire(tmp_path / "w", [])
    assert w.file_name("sse", "call.step") == "sse-call.step.json" and w.file_name("call", CID) == f"call-{CID}.json"
    assert w.file_name("error", "401-invalid_credentials") == "error-401-invalid_credentials.json"
    for kind, key in (("sse", "../x"), ("sse", "Call"), ("sse", "a" * 42), ("call", "abc"), ("call", "../" + CID), ("error", "401-../x"), ("me", "x"), ("other", "")):
        try:
            w.file_name(kind, key)
        except ValueError:
            continue
        raise AssertionError((kind, key))
    assert stat.S_IMODE((tmp_path / "w").stat().st_mode) == 0o700


def test_fetch_skips_404_and_prints_not_yet(tmp_path, capsys):
    w, r = pw.Wire(tmp_path / "w", []), preflight.Report()
    c = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(404, json={"error": {"code": "not_found"}})), base_url="http://x")
    assert pw.fetch(c, w, r, "calls", "/api/calls", state="live") is None
    assert list((tmp_path / "w").iterdir()) == [] and r.rows[0][1] == "NOT YET"
    assert "NOT YET: wire calls.json (/api/calls, owner gateway synapse-42)" in capsys.readouterr().out


def test_fetch_replaces_csrf_and_refuses_a_secret(tmp_path):
    w, r = pw.Wire(tmp_path / "w", ["tok"]), preflight.Report()
    c = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(200, json={"user": {}, "csrf": "REALCSRF"})), base_url="http://x")
    pw.fetch(c, w, r, "me", "/api/me")
    assert json.loads((tmp_path / "w/me.json").read_text())["csrf"] == "x"
    assert "REALCSRF" in w.secrets
    try:
        w.save("health", "", {"v": "tok"})
        raise AssertionError
    except ValueError:
        pass


def test_error_body_saved_by_status_and_code(tmp_path):
    w = pw.Wire(tmp_path / "w", [])
    pw.save_error(w, httpx.Response(401, json={"error": {"code": "invalid_credentials", "message": "m"}}))
    pw.save_error(w, httpx.Response(404, json={"error": {"code": "not_found"}}))
    assert [p.name for p in (tmp_path / "w").iterdir()] == ["error-401-invalid_credentials.json"]


def test_wire_dump_has_no_secret(tmp_path):
    token, pwd, csrf = "t" * 48, "Pf-secretpassword", "CSRFVALUE"
    w, r = pw.Wire(tmp_path / "w", [token, pwd]), preflight.Report()
    c = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(200, json={"csrf": csrf, "card": preflight.mask(CARD)})), base_url="http://x")
    pw.fetch(c, w, r, "me", "/api/me")
    pw.save_events(w, [("call.step", "1", {"text": f"card {preflight.mask(CARD)}"})], [])
    files = list((tmp_path / "w").iterdir())
    assert len(files) == 2
    for f in files:
        text = f.read_text()
        assert not any(s in text for s in (token, pwd, csrf, CARD, "4821")), f.name
        assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_main_does_not_shadow_the_stop_helper():
    import ast
    from pathlib import Path
    tree = ast.parse((Path(__file__).resolve().parents[1] / "scripts" / "preflight.py").read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    names = {t.id for n in ast.walk(main) if isinstance(n, ast.Assign) for tgt in n.targets for t in ast.walk(tgt) if isinstance(t, ast.Name)}
    assert "stop" not in names  # `stop(p)` in the cleanup must stay the process-stopping helper


class _Stream(httpx.SyncByteStream):
    def __init__(self, chunks, exc=None):
        self.chunks, self.exc = chunks, exc

    def __iter__(self):
        yield from self.chunks
        if self.exc:
            raise self.exc


def _sse(handler):
    r = preflight.Report()
    c = httpx.Client(base_url="http://x")
    pw.capture_sse(c, _NullWire(), r, threading.Event(), seconds=0.05, transport=httpx.MockTransport(handler))
    return r.rows[0][1:]


class _NullWire:
    def save(self, *a):
        return True


def test_sse_closed_after_200_is_normal():
    ev = b'event: call.step\ndata: {"a":1}\n\n'
    assert _sse(lambda q: httpx.Response(200, stream=_Stream([ev], httpx.ReadError("closed")))) == ("PASS", "1 event types")


def test_sse_read_timeout_after_200_without_event_is_not_yet():
    v = _sse(lambda q: httpx.Response(200, stream=_Stream([b": ping\n\n"], httpx.ReadTimeout("idle"))))
    assert v[0] == "NOT YET" and v[1].startswith("wire sse-* (no event seen); status 200, content-type") and "first bytes b': ping" in v[1]


def test_sse_429_and_401_fail_with_status():
    assert _sse(lambda q: httpx.Response(429, json={"error": {"code": "too_many_streams"}})) == ("FAIL", "status 429 too_many_streams")
    assert _sse(lambda q: httpx.Response(401)) == ("FAIL", "status 401")


def test_sse_connect_error_fails_with_type():
    def boom(q):
        raise httpx.ConnectError("no")
    assert _sse(boom) == ("FAIL", "ConnectError, status None")


def _ev(kind, i, cid=CID, data=None):
    return f"id: {i}\nevent: {kind}\ndata: {json.dumps(data or {'id': cid})}\n\n".encode()


def _seen(*events, status=200):
    return {"status": status, "events": [(k, str(i), {"id": c}) for k, i, c in events]}


def test_sse_summary_counts_the_played_call_only():
    r = preflight.Report()
    other = "b" * 32
    pw.sse_summary(r, _seen(("call.started", 1, other), ("call.started", 2, CID), ("call.step", 3, CID), ("call.transcript", 4, CID), ("call.ended", 5, CID)), CID)
    assert r.rows == [("SSE events seen: call.started=1 call.step=1 call.transcript=1 call.ended=1 (ids 1..5)", "PASS", "")]


def test_sse_summary_names_missing_kinds_and_skips_without_a_200():
    r = preflight.Report()
    pw.sse_summary(r, _seen(("call.started", 1, CID), ("call.ended", 2, "b" * 32)), CID)
    assert r.rows[0][1:] == ("FAIL", "missing call.step, call.transcript, call.ended")
    r = preflight.Report()
    pw.sse_summary(r, {"status": 404, "events": []}, CID)
    pw.sse_summary(r, _seen(), CID)
    assert r.rows == [("SSE events seen", "NOT YET", "no event seen")]


def _resume(seen, handler, tmp_path):
    r, w = preflight.Report(), pw.Wire(tmp_path / "w", [])
    pw.sse_resume(httpx.Client(base_url="http://x"), w, r, seen, seconds=0.2, transport=httpx.MockTransport(handler))
    return r.rows, w


def _handler(replay, stale=b"event: reset\ndata: {}\n\n", seen_headers=None):
    def h(q):
        if seen_headers is not None:
            seen_headers.append(q.headers["last-event-id"])
        body = stale if q.headers["last-event-id"] == "999999999" else replay
        return httpx.Response(200, stream=_Stream([body], httpx.ReadError("closed")))
    return h


SEEN = _seen(("call.started", 4, CID), ("call.step", 5, CID), ("call.transcript", 6, CID), ("call.ended", 7, CID))


def test_resume_passes_on_events_after_the_id_and_stale_id_resets(tmp_path):
    sent = []
    rows, w = _resume(SEEN, _handler(_ev("call.step", 5) + _ev("call.transcript", 6) + _ev("call.ended", 7), seen_headers=sent), tmp_path)
    assert sent == ["4", "999999999"]
    assert [r[1] for r in rows] == ["PASS", "PASS"] and "replayed 3 events after id 4" in rows[0][2]
    assert (tmp_path / "w/sse-call.step.json").exists() and (tmp_path / "w/sse-reset.json").exists()


def test_resume_fails_when_old_events_are_replayed_without_reset(tmp_path):
    rows, _ = _resume(SEEN, _handler(_ev("call.started", 4) + _ev("call.step", 5)), tmp_path)
    assert rows[0][1] == "FAIL" and rows[1][1] == "PASS"
    rows, _ = _resume(SEEN, _handler(_ev("call.step", 6) + _ev("call.step", 5)), tmp_path)
    assert rows[0][1] == "FAIL"


def test_resume_accepts_a_reset_and_fails_a_stale_id_without_one(tmp_path):
    rows, _ = _resume(SEEN, _handler(b"event: reset\ndata: {}\n\n", stale=_ev("call.step", 5)), tmp_path)
    assert rows[0][1:] == ("PASS", "reset seen after id 4") and rows[1][1] == "FAIL"


def test_resume_keeps_an_already_saved_sse_file(tmp_path):
    w = pw.Wire(tmp_path / "w", [])
    w.save("sse", "reset", {"event": "reset", "id": "", "data": "first"})
    r = preflight.Report()
    pw.sse_resume(httpx.Client(base_url="http://x"), w, r, SEEN, seconds=0.2, transport=httpx.MockTransport(_handler(b"event: reset\ndata: {}\n\n")))
    assert json.loads((tmp_path / "w/sse-reset.json").read_text())["data"] == "first"


def test_sse_live_passes_when_a_step_event_came_a_second_before_end():
    seen = {"status": 200, "end_at": 100.0, "events": [("call.step", "1", {"id": CID}), ("call.ended", "2", {"id": CID})], "times": [97.0, 100.5]}
    rep = preflight.Report()
    pw.sse_live(rep, seen, CID)
    assert rep.rows[0][1] == "PASS"


def test_sse_live_fails_when_everything_arrives_after_end():
    seen = {"status": 200, "end_at": 100.0, "events": [("call.step", "1", {"id": CID}), ("call.transcript", "2", {"id": CID})], "times": [100.2, 100.3]}
    rep = preflight.Report()
    pw.sse_live(rep, seen, CID)
    assert rep.rows[0][1] == "FAIL" and "call.step@+0.2s" in rep.rows[0][2]


def _flows_client(seen, versions=("v002", "v001", "v003")):
    def h(q):
        seen.append(q.url.path)
        if q.url.path == "/api/flows":
            return httpx.Response(200, json={"items": [{"name": "empty", "versions": []}, {"name": "main_flow", "versions": [{"version": v} for v in versions]}]})
        if q.url.path == "/api/flows/main_flow":
            return httpx.Response(404, json={"error": {"code": "not_found"}})
        return httpx.Response(200, json={"ok": q.url.path})
    return httpx.Client(transport=httpx.MockTransport(h), base_url="http://x")


def test_flow_names_are_validated(tmp_path):
    w = pw.Wire(tmp_path / "w", [])
    assert w.file_name("flow", "main_flow") == "flow-main_flow.json"
    assert w.file_name("flowver", "main_flow:v003") == "flow-main_flow-v003.json"
    assert [w.file_name(k, "") for k in ("flows", "lines", "catalogue")] == ["flows.json", "lines.json", "catalogue.json"]
    for kind, key in (("flow", "../x"), ("flow", "Main"), ("flow", "a-b"), ("flow", "a" * 42), ("flowver", "main:v1"), ("flowver", "main:v0001"), ("flowver", "../x:v001"), ("flowver", "main")):
        try:
            w.file_name(kind, key)
        except ValueError:
            continue
        raise AssertionError((kind, key))


def test_fetch_flows_oldest_newest_and_404_skip(tmp_path, capsys):
    seen, w, r = [], pw.Wire(tmp_path / "w", []), preflight.Report()
    pw.fetch_flows(_flows_client(seen), w, r)
    assert sorted(p.name for p in (tmp_path / "w").iterdir()) == ["flow-main_flow-v001.json", "flow-main_flow-v003.json", "flows.json"]
    assert "NOT YET: wire flow-main_flow.json" in capsys.readouterr().out
    assert "/api/flows/main_flow/versions/v002" not in seen


def test_fetch_flows_single_version_fetched_once(tmp_path):
    seen, w = [], pw.Wire(tmp_path / "w", [])
    pw.fetch_flows(_flows_client(seen, ("v001",)), w, preflight.Report())
    assert seen.count("/api/flows/main_flow/versions/v001") == 1


def test_flow_body_with_secret_is_refused(tmp_path):
    w, r = pw.Wire(tmp_path / "w", ["sekret"]), preflight.Report()
    c = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(200, json={"x": "sekret"})), base_url="http://x")
    try:
        pw.fetch(c, w, r, "catalogue", "/api/catalogue")
        raise AssertionError
    except ValueError:
        pass
    assert list((tmp_path / "w").iterdir()) == []


def test_unpin_and_check_on_a_call_without_a_flow(tmp_path):
    import sqlite3
    db = tmp_path / "s.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE calls (id TEXT, flow TEXT)")
        conn.execute("INSERT INTO calls VALUES ('a', '{}'), ('b', '{}')")
    preflight.unpin(db, "a")
    assert sqlite3.connect(db).execute("SELECT id, flow FROM calls ORDER BY id").fetchall() == [("a", None), ("b", "{}")]
    cid = "a" * 32

    def run(status, body, wire_dir):
        r = preflight.Report()
        c = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(status, json=body)), base_url="http://x")
        preflight.unpinned_check(c, pw.Wire(wire_dir, []), r, cid)
        return r.rows[-1][1:]
    step = "call without a pinned flow served with null flow fields"
    assert run(200, {"flow": None}, tmp_path / "w1") == ("PASS", "")
    assert (tmp_path / "w1" / f"call-{cid}.json").exists()
    assert run(200, {"flow": "main_flow"}, tmp_path / "w2")[0] == "FAIL"
    assert run(500, {}, tmp_path / "w3") == ("FAIL", "status 500")
    assert run(404, {}, tmp_path / "w4")[0] == "NOT YET"
    r = preflight.Report()
    preflight.unpinned_check(None, None, r, None)
    assert r.rows == [(step, "FAIL", "the call could not be played")]


def test_gateway_env_has_a_usage_summary_file_in_the_workspace(tmp_path):
    w = preflight.Workspace(tmp_path, tmp_path / "s.db", tmp_path / "a.jsonl", tmp_path / "console", tmp_path / "t", tmp_path / "h")
    env = preflight.gateway_env(w, tmp_path / "web")
    assert env["USAGE_SUMMARY_FILE"] == str(tmp_path / "usage.jsonl")


@pytest.mark.load_sensitive  # boots the gateway process and waits for it against a deadline
def test_gateway_launcher_serves_health_and_a_login_over_the_temp_flows(tmp_path):
    from synapse.console.store import init
    from synapse.console.users import Users
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    data, flows = tmp_path / "console", tmp_path / "flows"
    shutil.copytree(Path(__file__).resolve().parent.parent / "flows", flows)
    Users(init(data)).add_user("smoke-admin", "Pf-" + "9f3a1c7e5b2d4086", "admin")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>")
    env = {"GATEWAY_PORT": str(port), "CONSOLE_DATA_DIR": str(data), "CONSOLE_WEB_DIR": str(web), "FLOWS_ROOT": str(flows),
           "CONSOLE_CALLSTATE_URL": "http://127.0.0.1:9", "CONSOLE_INSECURE_LOOPBACK_COOKIES": "1"}
    p = preflight.start([sys.executable, "scripts/preflight_gateway.py"], env)
    try:
        base = f"http://127.0.0.1:{port}"
        assert preflight.wait_ready(base, 15, "/api/health")
        with httpx.Client(base_url=base, timeout=5) as c:
            assert c.get("/api/health").json()["ok"] is True
            r = c.post("/api/login", headers={"Origin": base}, json={"username": "smoke-admin", "password": "Pf-9f3a1c7e5b2d4086"})
            assert r.status_code == 204
            served = [i["name"] for i in c.get("/api/flows").json()["items"]]
            assert served and set(served) == set(json.loads((flows / "registry.json").read_text())["flows"])
    finally:
        preflight.stop(p)


from scripts import preflight_publish as pp  # noqa: E402


class Fake:
    """A gateway and a call-state in one dict: the pin of line main, the versions, the calls. `break_` names one behaviour to get wrong."""

    def __init__(self, tmp_path, break_=None, flow="lost_card_line", n=2, pin_v="v001", lines=None):
        self.flow, self.n, self.pin_v, self.lines = flow, n, pin_v, lines
        self.pin, self.break_ = (flow, pin_v, "s" + pin_v[1:].lstrip("0")), break_
        self.vers = {f"v{i:03d}": f"s{i}" for i in range(1, n + 1)}
        self.calls, self.wrote = {}, []
        self.handoff = tmp_path / "h.json"
        self.flows = tmp_path / "flows"
        self.flows.mkdir()
        (self.flows / ".lock").write_text("")
        self.gw = httpx.Client(transport=httpx.MockTransport(self.gateway), base_url="http://gw")
        self.cs = httpx.Client(transport=httpx.MockTransport(self.callstate), base_url="http://cs")

    def view(self, cid):
        f, v, _ = self.calls[cid]
        return {"id": cid, "flow": f, "version": v, "step": "lost_card" if v == f"v{self.n + 1:03d}" else "front", "graph_ref": {"flow": f, "version": v}}

    def callstate(self, q):
        p = q.url.path
        if p == "/calls":
            cid = f"{len(self.calls):032x}"
            self.calls[cid] = self.pin
            self.handoff.write_text(json.dumps({"call_id": cid, "worker_token": "w" * 8}))
            return httpx.Response(200, json={"call_id": cid})
        if p == "/staff/flows/adopted":
            if self.break_ == "unverified":
                return httpx.Response(200, json={"verified": False, "lines": {"main": dict(zip(("flow", "version", "sha256"), self.pin))}})
            return httpx.Response(200, json={"verified": True, "lines": {"main": dict(zip(("flow", "version", "sha256"), self.pin))}})
        if p.startswith("/staff/calls/"):
            return httpx.Response(200, json=self.view(p.rsplit("/", 1)[1]))
        return httpx.Response(200, json={})

    def gateway(self, q):
        p, body = q.url.path, (json.loads(q.content) if q.content else {})
        err = lambda s, c, d=None: httpx.Response(s, json={"error": {"code": c, "details": d}})
        if p == "/api/lines":
            return httpx.Response(200, json={"items": self.lines if self.lines is not None else [{"id": "main", "flow": self.pin[0], "version": self.pin[1]}]})
        if p == "/api/flows":
            return httpx.Response(200, json={"items": [{"name": self.flow, "versions": [{"version": v, "sha256": s} for v, s in self.vers.items()]}]})
        if p.endswith(f"/versions/v{self.n:03d}"):
            return httpx.Response(200, json={"graph": {"start": "front", "description": "d"}})
        if p == "/api/flows/validate":
            return httpx.Response(200, json={"ok": self.break_ != "invalid", "issues": [], "coverage": {}})
        if p.endswith("/drafts"):
            v = f"v{len(self.vers) + 1:03d}"
            self.vers[v] = "s" + v
            return httpx.Response(201, json={"version": v, "state": "candidate", "sha256": self.vers[v]})
        if p.endswith("/publish"):
            self.published = p.split("/")[-2]
            return httpx.Response(200, json={"state": "active", "gate": {"ok": True, "checks": []}})
        if p.endswith("/bind"):
            if (self.pin[0], self.pin[1]) != (body["expected"]["flow"], body["expected"]["version"]):
                return err(409, "stale_binding")
            if body["version"] != self.published and body["version"] != self.pin_v:
                return err(409, "bind_refused", {"reasons": ["version_candidate"]})
            self.pin = (body["flow"], body["version"], self.vers[body["version"]])
            return httpx.Response(200, json={"id": "main", "flow": body["flow"], "version": body["version"]})
        if p.startswith("/api/calls/"):
            return httpx.Response(200, json=self.view(p.rsplit("/", 1)[1]))
        return httpx.Response(404)


def run_publish(tmp_path, break_=None, wire=None):
    f, rep = Fake(tmp_path, break_), preflight.Report()
    pp.publish_and_bind(f.gw, {"X-CSRF-Token": "t"}, f.cs, "http://cs", {"X-Staff-Token": "t"}, f.handoff, f.flows, rep, wire)
    return f, rep, {s: v for s, v, _ in rep.rows}


def test_publish_and_bind_passes_every_step_and_rebinds_the_original(tmp_path):
    f, rep, got = run_publish(tmp_path)
    assert set(got.values()) == {"PASS"}, rep.summary()
    assert len(got) == 16 and f.pin[:2] == ("lost_card_line", "v001")


def test_publish_and_bind_fails_when_call_state_is_not_verified(tmp_path):
    _, rep, got = run_publish(tmp_path, "unverified")
    assert [s for s, v in got.items() if v == "FAIL"][0].startswith("call-state adopted the new pin")
    assert "FAIL" in got.values() and rep.exit_code() == 1


def test_publish_and_bind_stops_on_an_invalid_graph_verdict(tmp_path):
    _, _, got = run_publish(tmp_path, "invalid")
    assert got["canvas validate accepts the changed graph (POST /api/flows/validate)"] == "FAIL"


def test_publish_and_bind_marks_absent_routes_not_yet(tmp_path):
    f = Fake(tmp_path)
    f.gw = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(404)), base_url="http://gw")
    rep = preflight.Report()
    pp.publish_and_bind(f.gw, {}, f.cs, "http://cs", {}, f.handoff, f.flows, rep)
    assert [v for _, v, _ in rep.rows] == ["NOT YET"] and "owner gateway" in rep.rows[0][2]


def test_judge_maps_status(tmp_path):
    rep = preflight.Report()
    for code in (200, 404, 500):
        pp.judge(rep, "s", httpx.Response(code, json={"a": 1}), lambda b: b["a"] == 1)
    assert [v for _, v, _ in rep.rows] == ["PASS", "NOT YET", "FAIL"] and rep.rows[2][2] == "status 500"


def test_publish_wire_files_are_saved_and_a_secret_is_refused(tmp_path):
    wire = pw.Wire(tmp_path / "w", ["w" * 8])
    _, _, got = run_publish(tmp_path, wire=wire)
    assert sorted(p.name for p in (tmp_path / "w").iterdir()) == ["flows-draft.json", "flows-publish.json", "lines-bind.json", "staff-flows-adopted.json"]
    leaky, rep = pw.Wire(tmp_path / "w2", ["sv001"]), preflight.Report()
    pp.save(leaky, rep, "lines-bind", httpx.Response(200, json={"x": "sv001"}))
    assert rep.rows[0][1] == "FAIL" and not (tmp_path / "w2" / "lines-bind.json").exists()


def test_repo_flows_guard_sees_a_changed_file_and_a_clean_tree(tmp_path):
    repo = tmp_path / "repo"
    (repo / "flows").mkdir(parents=True)
    (repo / "flows" / "a.yaml").write_text("x")
    for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True)
    before, rep = pp.tree_hash(repo / "flows"), preflight.Report()
    pp.repo_flows_untouched(repo, before, rep)
    (repo / "flows" / "a.yaml").write_text("y")
    pp.repo_flows_untouched(repo, before, rep)
    assert [v for _, v, _ in rep.rows] == ["PASS", "FAIL"]


def test_set_ports_builds_the_urls_and_validates(tmp_path):
    import pytest
    try:
        preflight.set_ports(18900, 18911)
        assert (preflight.GW, preflight.CS) == ("http://127.0.0.1:18900", "http://127.0.0.1:18911")
        for bad in ((80, 18911), (70000, 18911), (8800, 18911), (18900, 8800), (18900, 18900)):
            with pytest.raises(ValueError):
                preflight.set_ports(*bad)
        assert preflight.GW == "http://127.0.0.1:18900"
    finally:
        preflight.set_ports(8900, 8911)
    assert (preflight.GW, preflight.CS) == ("http://127.0.0.1:8900", "http://127.0.0.1:8911")


def test_main_refuses_a_stack_port_before_starting_anything(capsys):
    assert preflight.main(["--web-dir", "/nonexistent", "--gateway-port", "8800"]) == 2
    assert "not allowed" in capsys.readouterr().err


def test_host_check_proves_both_sides_on_the_configured_port(monkeypatch):
    def run(port, allowed):
        def h(q):
            host = q.headers["host"]
            return httpx.Response(200, json={"ok": True}) if host == f"127.0.0.1:{allowed}" else httpx.Response(403, json={"error": {"code": "host_not_allowed"}})
        real = httpx.get
        monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Client(transport=httpx.MockTransport(h)).get(url, **kw))
        rep = preflight.Report()
        preflight.host_check(rep, "http://127.0.0.1:1", port)
        monkeypatch.setattr(httpx, "get", real)
        return rep.rows[0][1]
    assert run(8912, 8912) == "PASS"
    assert run(8912, 8900) == "FAIL"


def test_main_assigns_no_name_that_a_module_level_import_or_def_provides():
    """main() must not shadow an imported name (the --wire-dir path calls login())."""
    import ast
    tree = ast.parse((Path(__file__).resolve().parents[1] / "scripts" / "preflight.py").read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    module = {a.asname or a.name for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    module |= {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    local = {n.id for n in ast.walk(main) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    assert local & module == set()


def test_report_frames_name_files_and_lines_but_no_message():
    try:
        raise TypeError("secret-message")
    except TypeError as e:
        out = preflight.frames(e)
    assert "test_preflight.py:" in out and "secret-message" not in out


def test_main_refuses_a_port_something_else_already_holds(capsys):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        try:
            assert preflight.main(["--web-dir", "/nonexistent", "--gateway-port", str(port)]) == 2
        finally:
            preflight.set_ports(8900, 8911)
    assert "already in use" in capsys.readouterr().err


def test_publish_and_bind_takes_the_flow_and_pin_from_the_lines_api(tmp_path):
    f = Fake(tmp_path, flow="main_line", n=4, pin_v="v004")
    rep = preflight.Report()
    pp.publish_and_bind(f.gw, {"X-CSRF-Token": "t"}, f.cs, "http://cs", {"X-Staff-Token": "t"}, f.handoff, f.flows, rep)
    got = {s: v for s, v, _ in rep.rows}
    assert set(got.values()) == {"PASS"}, rep.summary()
    assert f.pin[:2] == ("main_line", "v004") and set(f.vers) == {f"v{i:03d}" for i in range(1, 7)}


def test_publish_and_bind_fails_clearly_when_main_is_not_in_the_lines_api(tmp_path):
    f = Fake(tmp_path, lines=[{"id": "other", "flow": "main_line", "version": "v004"}])
    rep = preflight.Report()
    pp.publish_and_bind(f.gw, {}, f.cs, "http://cs", {}, f.handoff, f.flows, rep)
    assert [v for _, v, _ in rep.rows] == ["FAIL"] and "line main" in rep.rows[0][2] and "GET /api/lines" in rep.rows[0][2]


def test_preflights_own_services_never_inherit_a_postgres_store(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setenv("STORE_BACKEND", "postgres")
    monkeypatch.setattr(preflight.subprocess, "Popen", lambda args, env, **kw: seen.update(env))
    preflight.start(["x"], {"STATE_DB": str(tmp_path / "s.db")})
    assert seen["STORE_BACKEND"] == "sqlite"


def test_sse_closed_before_the_first_read_is_normal(monkeypatch):
    """The closer thread can win the race against the first read on a loaded machine: run it before the read."""
    class Now:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            self.target()
    monkeypatch.setattr(pw.threading, "Thread", Now)
    stop = threading.Event()
    stop.set()
    r = preflight.Report()
    pw.capture_sse(httpx.Client(base_url="http://x"), _NullWire(), r, stop, seconds=0.05,
                   transport=httpx.MockTransport(lambda q: httpx.Response(200, stream=_Stream([b'event: a\ndata: {}\n\n']))))
    assert r.rows[0][1] == "NOT YET"
