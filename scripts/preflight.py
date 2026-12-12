"""Demo-1 preflight: the real console UI, gateway and call-state on loopback, no stack, no podman, no model.

Run with the project environment: .venv/bin/python scripts/preflight.py [--web-dir DIR] [--keep]
Prints PASS / NOT YET / FAIL per step (never a password, token or full card number); exits 1 only on a FAIL.
NOT YET means the route or screen is not built on this branch (the owner is named); a route that exists but answers wrongly is a FAIL."""
import argparse
import contextlib
import json
import os
import pty
import secrets
import select
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import traceback
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent
SID = "PA_preflight"  # the participant sid the worker reports for the caller; flow routes check it
sys.path.insert(0, str(REPO))  # run as a script
from synapse import seedfile  # noqa: E402
from scripts.preflight_publish import login, publish_and_bind, repo_flows_untouched, tree_hash  # noqa: E402
from scripts.preflight_wire import Wire, capture_sse, fetch, fetch_flows, sse_live, sse_resume, sse_summary, wrong_password_login  # noqa: E402
CS_PORT, GW_PORT = 8911, 8900
CS, GW = f"http://127.0.0.1:{CS_PORT}", f"http://127.0.0.1:{GW_PORT}"
STACK_CALLSTATE = 8800  # the compose stack's call-state: a preflight beside the stack must never take it
CARD = "4111111111111111"  # a planted fake, the same as e2e/tests/demo-1.spec.mjs
PIN, LAST4 = "", ""  # the seeded C1001's, read from the file call-state writes (main sets them once it is up); planted in speech too
BUILD = "cd synapse/console/web && npm ci --ignore-scripts && npm run build"
OWNER_CS, OWNER_GW, OWNER_UI = "call-live synapse-d1", "gateway synapse-42", "console-screens synapse-45"


def set_ports(gateway: int, callstate: int) -> None:
    """Sets the module's ports and URLs (main calls it once, before anything starts). Raises ValueError on a bad pair."""
    for n in (gateway, callstate):
        if not 1024 <= n <= 65535 or n == STACK_CALLSTATE:
            raise ValueError(f"port {n} is not allowed: use 1024-65535 and not {STACK_CALLSTATE}")
    if gateway == callstate:
        raise ValueError("the gateway and call-state ports must differ")
    global CS_PORT, GW_PORT, CS, GW
    CS_PORT, GW_PORT = callstate, gateway
    CS, GW = f"http://127.0.0.1:{CS_PORT}", f"http://127.0.0.1:{GW_PORT}"


def host_check(report: Report, base: str, port: int) -> None:
    """The gateway's Host check on its configured port: its own host:port is served, another port or name is a 403 host_not_allowed."""
    def get(host):
        return httpx.get(base + "/api/health", headers={"Host": host})
    ok = get(f"127.0.0.1:{port}").status_code == 200
    other = get(f"127.0.0.1:{port + 1}")
    evil = get("evil.example")
    refused = all(r.status_code == 403 and "host_not_allowed" in r.text for r in (other, evil))
    report.add("wrong host refused, own host:port accepted", "PASS" if ok and refused else "FAIL",
               "" if ok and refused else f"own {200 if ok else 'refused'}, other port {other.status_code}, other name {evil.status_code}")


def frames(e: BaseException) -> str:
    """Where an exception came from: one indented line per frame, file basename:line function. No message, no locals."""
    return "".join(f"\n          {Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(e.__traceback__))


def mask(card: str) -> str:
    return "*" * (len(card) - 4) + card[-4:]


def new_password(name: str) -> str:
    while True:  # the rule bans the user name inside the password; 24 hex chars always have 8+ different ones in practice
        p = "Pf-" + secrets.token_hex(12)
        if name.casefold() not in p.casefold() and len(set(p)) >= 8:
            return p


def probe(client: httpx.Client, method: str, url: str, **kw) -> tuple[str, int]:
    """PASS on 2xx, NOT YET when the route is absent (404/405), FAIL otherwise. Returns only the status, never the body."""
    code = client.request(method, url, **kw).status_code
    return ("PASS" if 200 <= code < 300 else "NOT YET" if code in (404, 405) else "FAIL"), code


class Report:
    def __init__(self):
        self.rows: list[tuple[str, str, str]] = []

    def add(self, step: str, verdict: str, note: str = "") -> str:
        self.rows.append((step, verdict, note))
        return verdict

    def summary(self) -> str:
        return "\n".join(f"{v:7} {s}" + (f"  {n}" if n else "") for s, v, n in self.rows)

    def exit_code(self) -> int:
        return int(any(v == "FAIL" for _, v, _ in self.rows))


@dataclass
class Workspace:
    root: Path
    callstate_db: Path
    audit: Path
    console_data: Path
    staff_token: Path
    handoff: Path


@contextlib.contextmanager
def workspace(keep: bool = False):
    root = Path(tempfile.mkdtemp(prefix="synapse-preflight-"))
    os.chmod(root, 0o700)
    w = Workspace(root, root / "state.db", root / "audit.jsonl", root / "console", root / "staff.token", root / "handoff.json")
    w.console_data.mkdir(mode=0o700)
    for f, text in ((w.staff_token, secrets.token_hex(24)), (w.handoff, "")):
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
    try:
        yield w
    finally:
        if not keep:
            shutil.rmtree(root, ignore_errors=True)


def gateway_env(w: Workspace, web_dir: Path) -> dict:
    return {"CONSOLE_DATA_DIR": str(w.console_data), "CONSOLE_WEB_DIR": str(web_dir), "CONSOLE_CALLSTATE_URL": CS,
            "CONSOLE_INSECURE_LOOPBACK_COOKIES": "1", "STAFF_TOKEN_FILE": str(w.staff_token),
            "GATEWAY_PORT": str(GW_PORT), "FLOWS_ROOT": str(w.root / "flows"),  # the gateway writes the temp copy, never the repo's flows/
            "USAGE_SUMMARY_FILE": str(w.root / "usage.jsonl")}  # the cost routes read it; as compose.demo.yaml sets it


def wait_ready(base: str, seconds: float = 15, path: str = "/") -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            httpx.get(base + path, headers={"Origin": base}, timeout=1)
            return True  # any answer means the listener is up
        except httpx.TransportError:
            time.sleep(0.2)
    return False


def start(args: list[str], env: dict) -> subprocess.Popen:
    # preflight's services are throwaways on their own files (unpin edits one): never the caller's Postgres store
    return subprocess.Popen(args, env={**os.environ, "STORE_BACKEND": "sqlite", **env}, cwd=REPO, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop(p: subprocess.Popen) -> None:
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def restart(p: subprocess.Popen, args: list[str], env: dict, base: str, seconds: float = 15) -> tuple[subprocess.Popen, bool]:
    """Stops the child by PID and starts the same command again (same env, so the same state db); True when it answers."""
    stop(p)
    q = start(args, env)
    return q, wait_ready(base, seconds)


def seed_bank(db: Path, out: Path) -> int:
    """`python -m synapse.callstate seed-bank`: call-state starts with an empty bank, so the sample customers come from here."""
    env = {**os.environ, "SYNAPSE_DEMO_SEED": "1", "STORE_BACKEND": "sqlite"}
    return subprocess.run([sys.executable, "-m", "synapse.callstate", "seed-bank", "--db", str(db), "--out", str(out)], env=env, cwd=REPO,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False).returncode


def add_admin(name: str, password: str, data_dir: Path) -> int:
    """`python -m synapse.console users add NAME --roles admin,supervisor` under a pty: the command only takes a typed password."""
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["CONSOLE_DATA_DIR"] = str(data_dir)
        os.chdir(REPO)
        os.execv(sys.executable, [sys.executable, "-m", "synapse.console", "users", "add", name, "--roles", "admin,supervisor"])
    sent, buf, end = 0, b"", time.time() + 60
    while time.time() < end:
        if not select.select([fd], [], [], 1)[0]:
            continue
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        if b"password" in buf.lower() and sent < 2:
            sent += 1
            os.write(fd, password.encode() + b"\n")
            buf = b""
    else:
        os.kill(pid, 15)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def worker_flow_walk(c: httpx.Client, cid: str, auth: dict) -> str | None:
    """What the worker does at a handoff on lost_card_line: handoff to lost_card, joined, then flow/entered for the step.
    Returns the step the flow reports afterwards."""
    c.post(f"/calls/{cid}/handoff", headers=auth, json={"to": "lost_card"})
    c.post(f"/calls/{cid}/joined", headers=auth, json={"agent": "lost_card"})
    c.post(f"/calls/{cid}/flow/entered", headers=auth, json={"step": "lost_card"})
    r = c.get(f"/calls/{cid}/flow", headers=auth)
    return r.json().get("step") if r.status_code == 200 else None


def play_call(c: httpx.Client, base: str, handoff: Path, report: Report, staff_token: str = "", pause: float = 0) -> dict:
    """One call by HTTP against call-state, `pause` seconds between the worker's actions (so events arrive one by one).
    Returns the verdict of each step; the call id is in out['id'] and the monotonic time of /end in out['end_at']."""
    out: dict = {}
    out["cursor"] = feed_cursor(c, {"X-Staff-Token": staff_token})
    r = c.post("/calls", headers={"Origin": base}, json={"line": "main"})
    if r.status_code == 503:  # the line is not bound: still a call, on the default
        r = c.post("/calls", headers={"Origin": base})
    out["start"] = report.add("start a call on line main", "PASS" if r.status_code == 200 else "FAIL", f"status {r.status_code}")
    if r.status_code != 200:
        out["end"] = "FAIL"
        return out
    cid = r.json()["call_id"]
    out["id"] = cid
    meta = json.loads(handoff.read_text() or "{}")
    if meta.get("call_id") != cid:
        out["end"] = report.add("worker token handoff", "FAIL", "the fake dispatcher wrote nothing for this call")
        return out
    auth = {"Authorization": f"Bearer {meta['worker_token']}", "X-Caller-Sid": SID}

    def worker(step, path, body=None, what="status"):
        v, code = probe(c, "POST", f"/calls/{cid}/{path}", headers=auth, **({"json": body} if body is not None else {}))
        return out.setdefault(step, report.add(step, v, f"{what} {code}" if v == "FAIL" else ""))

    worker("caller joined", "caller_joined", {"sid": SID})
    time.sleep(pause)
    # the handoff gate needs a verified caller; the customer is the planted one the CARD and PIN above belong to
    probe(c, "POST", f"/calls/{cid}/verify", headers={"X-Keypad-Token": r.json()["keypad_token"]},
          json={"customer_id": "C1001", "pin": PIN, "card_last4": LAST4})
    # the bound flow: front -> (handoff_lost_card) -> lost_card (main_line and lost_card_line share it), the way the worker moves the pinned flow
    worker("handoff", "handoff", {"to": "lost_card"})
    time.sleep(pause)
    worker("joined", "joined", {"agent": "lost_card"})
    c.post(f"/calls/{cid}/flow/entered", headers=auth, json={"step": "lost_card"})
    r = c.get(f"/calls/{cid}/flow", headers=auth)
    pos = r.json() if r.status_code == 200 else {}
    out["flow_step"] = pos.get("step")
    bound = json.loads((REPO / "flows" / "entrypoints.json").read_text())["lines"]["main"]  # the line the call asked for
    good = (pos.get("flow"), pos.get("version"), pos.get("step")) == (bound["flow"], bound["version"], "lost_card")
    report.add(f"call pinned to {bound['flow']} {bound['version']} and moved to step lost_card", "PASS" if good else "FAIL",
               "" if good else f"flow {pos.get('flow')} {pos.get('version')} step {pos.get('step')} (status {r.status_code})")
    time.sleep(pause)
    for seq, (who, text) in enumerate((("caller", f"my card is {CARD} and my pin is {PIN}"), ("agent", "thanks, I can help with that card"))):
        time.sleep(pause)
        v, code = probe(c, "POST", f"/calls/{cid}/transcript", headers=auth, json={"who": who, "text": text, "seq": seq})
        out["transcript " + who] = report.add(f"transcript line from the {who} (W1 POST /calls/{{id}}/transcript)",
                                              v, f"owner {OWNER_CS}" if v == "NOT YET" else f"status {code}" if v == "FAIL" else "")
    staff_live(c, cid, report, {"X-Staff-Token": staff_token})
    time.sleep(pause)
    out["end_at"] = time.monotonic()
    worker("end", "end")
    return out


def play_unpinned(c: httpx.Client, base: str, handoff: Path) -> str | None:
    """A third call, join -> end with no flow step; None when call-state refused any part of it."""
    r = c.post("/calls", headers={"Origin": base}, json={"line": "main"})
    if r.status_code != 200:
        return None
    cid = r.json()["call_id"]
    auth = {"Authorization": "Bearer " + json.loads(handoff.read_text())["worker_token"], "X-Caller-Sid": SID}
    ok = all(c.post(f"/calls/{cid}/{p}", headers=auth, json={"sid": SID} if p == "caller_joined" else None).status_code == 200
             for p in ("caller_joined", "end"))
    return cid if ok else None


def unpin(db: Path, cid: str) -> None:
    """POST /calls always pins a flow (an unknown or test-only line is a 503, no call), so the only way to a call with
    flow null is a stored row without one, like a row from before flows. Run with call-state stopped."""
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE calls SET flow = NULL WHERE id = ?", (cid,))


def unpinned_check(gw: httpx.Client, wire, report: Report, cid: str | None) -> None:
    step = "call without a pinned flow served with null flow fields"
    if cid is None:
        report.add(step, "FAIL", "the call could not be played")
        return
    fetch(gw, wire, report, "call", f"/api/calls/{cid}", cid)
    r = gw.get(f"/api/calls/{cid}")
    if r.status_code in (404, 405):
        report.add(step, "NOT YET", f"owner {OWNER_GW}")
    else:
        good = r.status_code == 200 and r.json().get("flow") is None
        report.add(step, "PASS" if good else "FAIL", "" if good else f"status {r.status_code}")


def staff_get(c: httpx.Client, path: str, headers: dict | None = None, **params) -> httpx.Response:
    return c.get(path, headers=headers or {}, params=params)


def check(report: Report, step: str, r: httpx.Response, ok, why: str = "") -> bool | None:
    """A 404/405 is NOT YET; any other non-2xx or a wrong body is FAIL (status only); None when the route is absent."""
    if r.status_code in (404, 405):
        report.add(step, "NOT YET", f"owner {OWNER_CS}")
        return None
    good = 200 <= r.status_code < 300 and ok(r.json())
    report.add(step, "PASS" if good else "FAIL", "" if good else (why + " " if 200 <= r.status_code < 300 else "") + f"status {r.status_code}")
    return good


def staff_live(c: httpx.Client, cid: str, report: Report, hdr: dict) -> None:
    """S1 the live list, S2 the masked detail, and the two refusals, while the call is live."""
    check(report, "staff list shows the live call (S1 GET /staff/calls)", staff_get(c, "/staff/calls", hdr, state="live"),
          lambda b: any(i.get("id") == cid and i.get("state") == "live" and {"step", "agent"} <= i.keys() for i in b["items"]),
          "call or its step/agent fields missing")

    def masked(b):
        text = " ".join(t["text"] for t in b["transcript"])
        return text != "" and CARD not in text and PIN not in text and ("withheld" in text or "*" in text)
    check(report, "staff detail masks the card and PIN (S2 GET /staff/calls/{id})", staff_get(c, f"/staff/calls/{cid}", hdr), masked, "transcript not masked")
    for step, h in (("without the header", {}), ("with a wrong token", {"X-Staff-Token": "0" * 48})):
        r = staff_get(c, f"/staff/calls/{cid}", h)
        if r.status_code in (404, 405):
            report.add(f"staff route refuses {step}", "NOT YET", f"owner {OWNER_CS}")
        else:
            report.add(f"staff route refuses {step}", "PASS" if r.status_code == 403 else "FAIL", "" if r.status_code == 403 else f"status {r.status_code}")


def staff_after_end(c: httpx.Client, cid: str, cursor: int | None, report: Report, hdr: dict) -> None:
    """S3 the event feed for the call, then the ended reason on the detail."""
    if cursor is not None:
        def events(b):
            mine = [e for e in b["items"] if e.get("id") == cid]
            kinds = {e["kind"] for e in mine}
            return {"call.started", "call.step", "call.transcript", "call.ended"} <= kinds and all("trace_id" in e for e in mine)
        check(report, "event feed carries started, step, transcript, ended (S3 GET /staff/events)",
              staff_get(c, "/staff/events", hdr, after=cursor), events, "kind or trace_id missing")
    else:
        report.add("event feed carries started, step, transcript, ended (S3 GET /staff/events)", "NOT YET", f"owner {OWNER_CS}")
    check(report, "ended call has an ended_reason (S2 GET /staff/calls/{id})", staff_get(c, f"/staff/calls/{cid}", hdr),
          lambda b: b.get("state") == "ended" and b.get("ended_reason") is not None, "no ended_reason")


def feed_cursor(c: httpx.Client, hdr: dict) -> int | None:
    r = staff_get(c, "/staff/events", hdr)
    return r.json().get("next") if r.status_code == 200 else None


def run_playwright(web: dict, report: Report, root: Path, spec: str = "preflight.spec.mjs", timeout: int = 180) -> None:
    """Runs the separate preflight config; the spec writes one JSON row per step to RESULT."""
    e2e = REPO / "e2e"
    link = e2e / "node_modules"
    result = root / (spec + ".json")
    npx = shutil.which("npx")
    if not link.exists() or not npx:
        report.add("browser steps", "FAIL", "e2e/node_modules or npx is missing")
        return
    try:
        subprocess.run([npx, "playwright", "test", "-c", "playwright.preflight.config.mjs", spec], cwd=e2e, timeout=timeout, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                       env={**os.environ, **web, "PREFLIGHT_RESULT": str(result), "PREFLIGHT_PAGES_RESULT": str(result), "PREFLIGHT_BASE": GW, "PREFLIGHT_GW_PORT": str(GW_PORT)})
    except subprocess.TimeoutExpired:
        report.add("browser steps", "FAIL", f"timed out after {timeout} s")
    rows = json.loads(result.read_text()) if result.exists() else []
    if not rows:
        report.add("browser steps", "FAIL", "the browser run left no result")
    for row in rows:
        report.add(row["step"], row["verdict"], row.get("note", ""))


def main(argv=None) -> int:
    global PIN, LAST4
    ap = argparse.ArgumentParser()
    ap.add_argument("--web-dir")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--wire-dir", nargs="?", const="results/wire", help="save the gateway's raw JSON bodies here (default folder results/wire/)")
    ap.add_argument("--gateway-port", type=int, default=8900, help="port for the gateway (default 8900)")
    ap.add_argument("--callstate-port", type=int, default=8911, help="port for call-state (default 8911)")
    a = ap.parse_args(argv)
    try:
        set_ports(a.gateway_port, a.callstate_port)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    for port in (GW_PORT, CS_PORT):  # a held port would make the health check pass against someone else's server
        with socket.socket() as sk:
            if sk.connect_ex(("127.0.0.1", port)) == 0:
                print(f"port {port} is already in use: pick another with --gateway-port/--callstate-port", file=sys.stderr)
                return 2
    web_dir = Path(a.web_dir) if a.web_dir else REPO / "synapse/console/web/dist"
    if not (web_dir / "index.html").is_file():
        print(f"the console web build is missing at {web_dir.name}/: build it with `{BUILD}` or pass --web-dir", file=sys.stderr)
        return 2
    report, procs = Report(), []
    with workspace(a.keep) as w:
        try:
            token = w.staff_token.read_text()
            cs_env = {"CALLSTATE_PORT": str(CS_PORT), "LIVEKIT_API_KEY": "preflight-fake-key",
                      "LIVEKIT_API_SECRET": "preflight-fake-secret-" + "0" * 24, "STAFF_TOKEN_FILE": str(w.staff_token),
                      "STATE_DB": str(w.callstate_db), "AUDIT_LOG": str(w.audit), "HANDOFF_FILE": str(w.handoff),
                      "FLOWS_ROOT": str(w.root / "flows"),
                      "SYNAPSE_DEMO_SEED": "1",  # the demo routes; the bank itself is seeded by seed-bank below
                      "ESCALATION_HUMANS": "1"}  # as compose.demo.yaml: without it /staff/routing/mode is 404 and /api/routing/mode 503
            repo_flows = tree_hash(REPO / "flows")
            shutil.copytree(REPO / "flows", w.root / "flows")  # call-state reads a copy: the repo's own folder is never touched
            procs.append(start([sys.executable, "scripts/preflight_callstate.py"], cs_env))
            if report.add("call-state starts", "PASS" if wait_ready(CS) else "FAIL") == "FAIL":
                return report_out(report)
            code = seed_bank(w.callstate_db, w.root / "bank.env")  # start made empty tables; C1001's random credentials are read below
            if report.add("bank seeded by seed-bank", "PASS" if code == 0 else "FAIL", f"exit {code}") == "FAIL":
                return report_out(report)
            bank = {(k, n): v for k, n, v in seedfile.read_section(w.root / "bank.env", "bank")}
            PIN, LAST4 = bank[("pin", "C1001")], bank[("debit-last4", "C1001")]
            name, password = f"preflight-{secrets.token_hex(3)}", None
            password = new_password(name)
            code = add_admin(name, password, w.console_data)
            if report.add("admin made by the local command", "PASS" if code == 0 else "FAIL", f"exit {code}") == "FAIL":
                return report_out(report)
            gw_env = gateway_env(w, web_dir)
            procs.append(start([sys.executable, "scripts/preflight_gateway.py"], gw_env))
            if report.add("gateway starts", "PASS" if wait_ready(GW, path="/api/health") else "FAIL") == "FAIL":
                return report_out(report)
            host_check(report, GW, GW_PORT)
            hdr = {"X-Staff-Token": token}
            gw, wire, stop_sse, seen, sse_thread = httpx.Client(base_url=GW, timeout=10), None, threading.Event(), {}, None
            if a.wire_dir:
                wire = Wire(REPO / a.wire_dir, [token, password])
                first = gw.post("/api/login", headers={"Origin": GW}, json={"username": name, "password": password})
                report.add("wire login", "PASS" if first.status_code == 204 else "FAIL", f"status {first.status_code}")
                fetch(gw, wire, report, "me", "/api/me")
                fetch(gw, wire, report, "health", "/api/health")
                fetch_flows(gw, wire, report)
                fetch(gw, wire, report, "lines", "/api/lines")
                fetch(gw, wire, report, "catalogue", "/api/catalogue")
                wrong_password_login(gw, wire, report, name, GW, secrets.token_hex)
                sse_thread = threading.Thread(target=capture_sse, args=(gw, wire, report, stop_sse), kwargs={"seen": seen, "seconds": 90}, daemon=True)
                sse_thread.start()
            with httpx.Client(base_url=CS, timeout=10) as c:
                call = play_call(c, CS, w.handoff, report, token, pause=2)
                seen["end_at"] = call.get("end_at", time.monotonic())  # the capture was opened before the call and stays open past /end
                if call.get("id"):
                    staff_after_end(c, call["id"], call.get("cursor"), report, hdr)
            with httpx.Client(base_url=CS, timeout=10) as c:
                bare = play_unpinned(c, CS, w.handoff)
            stop(procs[0])  # same state dir: the ended call must still be there
            if bare:
                unpin(w.callstate_db, bare)
            procs[0], up = restart(procs[0], [sys.executable, "scripts/preflight_callstate.py"], cs_env, CS)
            if report.add("call-state restarts", "PASS" if up else "FAIL") == "PASS" and call.get("id"):
                with httpx.Client(base_url=CS, timeout=10) as c:
                    check(report, "ended call and reason survive a restart (S2 GET /staff/calls/{id})", staff_get(c, f"/staff/calls/{call['id']}", hdr),
                          lambda b: b.get("state") == "ended" and b.get("ended_reason") is not None, "ended call lost")
            with httpx.Client(base_url=CS, timeout=10) as c:  # a second call, left live, for the live detail page
                live = c.post("/calls", headers={"Origin": CS}, json={"line": "main"})
                if live.status_code == 200:  # it is in the flow's second step, like a real live call
                    live_auth = {"Authorization": "Bearer " + json.loads(w.handoff.read_text())["worker_token"], "X-Caller-Sid": SID}
                    c.post(f"/calls/{live.json()['call_id']}/caller_joined", headers=live_auth, json={"sid": SID})
                    worker_flow_walk(c, live.json()["call_id"], live_auth)
            web = {"PREFLIGHT_USER": name, "PREFLIGHT_PASSWORD": password, "PREFLIGHT_CALL_ID": call.get("id", ""),
                   "PREFLIGHT_LIVE_ID": live.json().get("call_id", "") if live.status_code == 200 else "",
                   "PREFLIGHT_CARD": CARD, "PREFLIGHT_PIN": PIN}
            if wire:
                fetch(gw, wire, report, "calls", "/api/calls", state="live")
                for cid in (call.get("id"), web["PREFLIGHT_LIVE_ID"]):  # one after the end, one while live
                    if cid:
                        fetch(gw, wire, report, "call", f"/api/calls/{cid}", cid)
                unpinned_check(gw, wire, report, bare)
                time.sleep(max(0, 5 - (time.monotonic() - seen["end_at"])))  # the gateway polls call-state about once a second
                stop_sse.set()
                sse_thread.join(5)  # the capture stream is closed before the resume connections open
                sse_summary(report, seen, call.get("id", ""))
                sse_live(report, seen, call.get("id", ""))
                sse_resume(gw, wire, report, seen)
            run_playwright(web, report, w.root)
            run_playwright(web, report, w.root, "preflight-pages.spec.mjs", 300)
            # last, so the browser specs run on the original flows; the run ends with the line bound back to the original version
            with httpx.Client(base_url=GW, timeout=20) as pub, httpx.Client(base_url=CS, timeout=10) as c:
                wh = login(pub, GW, name, password)
                if wh is None:
                    report.add("publish-and-bind login", "FAIL")
                else:
                    publish_and_bind(pub, wh, c, CS, hdr, w.handoff, w.root / "flows", report, wire)
            repo_flows_untouched(REPO, repo_flows, report)
        except Exception as e:  # a real failure of the script itself: name the type only
            report.add("preflight", "FAIL", type(e).__name__ + frames(e))
        finally:
            for p in procs:
                stop(p)
    return report_out(report)


def report_out(report: Report) -> int:
    print(report.summary())
    return report.exit_code()


if __name__ == "__main__":
    sys.exit(main())
