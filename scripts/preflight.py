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
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))  # run as a script
CS_PORT, GW_PORT = 8911, 8900
CS, GW = f"http://127.0.0.1:{CS_PORT}", f"http://127.0.0.1:{GW_PORT}"
CARD, PIN = "4111111111111111", "4821"  # planted fakes, the same as e2e/tests/demo-1.spec.mjs
BUILD = "cd synapse/console/web && npm ci --ignore-scripts && npm run build"
OWNER_CS, OWNER_GW, OWNER_UI = "call-live synapse-d1", "gateway synapse-42", "console-screens synapse-45"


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
    return subprocess.Popen(args, env={**os.environ, **env}, cwd=REPO, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop(p: subprocess.Popen) -> None:
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def add_admin(name: str, password: str, data_dir: Path) -> int:
    """`python -m synapse.console users add NAME --role admin` under a pty: the command only takes a typed password."""
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["CONSOLE_DATA_DIR"] = str(data_dir)
        os.chdir(REPO)
        os.execv(sys.executable, [sys.executable, "-m", "synapse.console", "users", "add", name, "--role", "admin"])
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


def play_call(c: httpx.Client, base: str, handoff: Path, report: Report, staff_token: str = "") -> dict:
    """One call by HTTP against call-state. Returns the verdict of each step; the call id is in out['id']."""
    out: dict = {}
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
    auth = {"Authorization": f"Bearer {meta['worker_token']}"}

    def worker(step, path, body=None, what="status"):
        v, code = probe(c, "POST", f"/calls/{cid}/{path}", headers=auth, **({"json": body} if body is not None else {}))
        return out.setdefault(step, report.add(step, v, f"{what} {code}" if v == "FAIL" else ""))

    worker("caller joined", "caller_joined")
    from synapse.specialists import names  # a real specialist name
    to = sorted(names())[0]
    worker("handoff", "handoff", {"to": to})
    worker("joined", "joined", {"agent": to})
    for who, text in (("caller", f"my card is {CARD} and my pin is {PIN}"), ("agent", "thanks, I can help with that card")):
        v, code = probe(c, "POST", f"/calls/{cid}/transcript", headers=auth, json={"who": who, "text": text})
        out["transcript " + who] = report.add(f"transcript line from the {who} (W1 POST /calls/{{id}}/transcript)",
                                              v, f"owner {OWNER_CS}" if v == "NOT YET" else f"status {code}" if v == "FAIL" else "")
    v, code = probe(c, "GET", f"/staff/calls/{cid}", headers={"X-Staff-Token": staff_token})
    out["staff read"] = report.add("staff read of the call (S2 GET /staff/calls/{id})", v,
                                   f"owner {OWNER_CS}" if v == "NOT YET" else f"status {code}" if v == "FAIL" else "")
    worker("end", "end")
    return out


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
                       env={**os.environ, **web, "PREFLIGHT_RESULT": str(result), "PREFLIGHT_PAGES_RESULT": str(result), "PREFLIGHT_BASE": GW})
    except subprocess.TimeoutExpired:
        report.add("browser steps", "FAIL", f"timed out after {timeout} s")
    rows = json.loads(result.read_text()) if result.exists() else []
    if not rows:
        report.add("browser steps", "FAIL", "the browser run left no result")
    for row in rows:
        report.add(row["step"], row["verdict"], row.get("note", ""))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--web-dir")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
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
                      "STATE_DB": str(w.callstate_db), "AUDIT_LOG": str(w.audit), "HANDOFF_FILE": str(w.handoff)}
            procs.append(start([sys.executable, "scripts/preflight_callstate.py"], cs_env))
            if report.add("call-state starts", "PASS" if wait_ready(CS) else "FAIL") == "FAIL":
                return report_out(report)
            name, password = f"preflight-{secrets.token_hex(3)}", None
            password = new_password(name)
            code = add_admin(name, password, w.console_data)
            if report.add("admin made by the local command", "PASS" if code == 0 else "FAIL", f"exit {code}") == "FAIL":
                return report_out(report)
            gw_env = {"CONSOLE_DATA_DIR": str(w.console_data), "CONSOLE_WEB_DIR": str(web_dir), "CONSOLE_CALLSTATE_URL": CS,
                      "CONSOLE_INSECURE_LOOPBACK_COOKIES": "1", "STAFF_TOKEN_FILE": str(w.staff_token)}
            procs.append(start([sys.executable, "-m", "synapse.console", "serve", "--port", str(GW_PORT)], gw_env))
            if report.add("gateway starts", "PASS" if wait_ready(GW, path="/api/health") else "FAIL") == "FAIL":
                return report_out(report)
            wrong = httpx.get(GW + "/api/health", headers={"Host": "evil.example"})
            ok = wrong.status_code == 403 and "host_not_allowed" in wrong.text
            report.add("wrong host refused", "PASS" if ok else "FAIL", "" if ok else f"status {wrong.status_code}")
            with httpx.Client(base_url=CS, timeout=10) as c:
                call = play_call(c, CS, w.handoff, report, token)
            with httpx.Client(base_url=CS, timeout=10) as c:  # a second call, left live, for the live detail page
                live = c.post("/calls", headers={"Origin": CS}, json={"line": "main"})
            web = {"PREFLIGHT_USER": name, "PREFLIGHT_PASSWORD": password, "PREFLIGHT_CALL_ID": call.get("id", ""),
                   "PREFLIGHT_LIVE_ID": live.json().get("call_id", "") if live.status_code == 200 else "",
                   "PREFLIGHT_CARD": CARD, "PREFLIGHT_PIN": PIN}
            run_playwright(web, report, w.root)
            run_playwright(web, report, w.root, "preflight-pages.spec.mjs", 300)
        except Exception as e:  # a real failure of the script itself: name the type only
            report.add("preflight", "FAIL", type(e).__name__)
        finally:
            for p in procs:
                stop(p)
    return report_out(report)


def report_out(report: Report) -> int:
    print(report.summary())
    return report.exit_code()


if __name__ == "__main__":
    sys.exit(main())
