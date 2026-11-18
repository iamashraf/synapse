"""A fake demo stack on loopback for the preflight's offline self-test: console, knowledge, studio, caller page and Langfuse in one server.
`serve(over)` yields the env dict for scripts.preflight_demo3; `over` maps a path to (status, body) to break one answer (path as the
tests spell it; per-role: a (role, path) key). No network beyond 127.0.0.1, no docker, no secret (the passwords are made-up)."""
import contextlib
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PW = "fake-pass-NOT-A-SECRET"
TOKEN = "fake-call-token-NOT-A-SECRET"
NAMES = {"demo-admin-1": "admin", "demo-sup-1": "supervisor", "demo-agent-1": "agent"}
OK = {"/api/health": {"status": "ok"}, "/healthz": {"status": "ok", "passages": 12}, "/api/public/health": {"status": "OK"},
      "/api/routing/mode": {"mode": 1}, "/api/team/presence": {}, "/api/queue/overview": {}, "/api/alerts": {},
      "/api/tools": {"items": [{"name": "balance", "connector": None, "state": "active"},
                               {"name": "fx_rate", "connector": "bank-fx", "state": "active"}]}}
ALLOW = {"/api/routing/mode": {"admin", "supervisor"}, "/api/alerts": {"supervisor"}, "/api/tools": {"admin"},
         "/api/team/presence": {"supervisor"}, "/api/queue/overview": {"supervisor"}}


def handler(over):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def role(self):
            return self.headers.get("cookie", "").removeprefix("role=") or None

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("content-length", 0)))
            if self.path == "/api/login":
                if self.headers.get("origin") != f"http://{self.headers.get('host')}":  # same rule as the console's CSRF check
                    return self.send(403, {"detail": "bad origin"})
                b = json.loads(raw)
                ok = NAMES.get(b["username"]) and b["password"] == PW and ("login", "") not in over
                if not ok:
                    return self.send(401, {"detail": "no"})
                self.send_response(over.get(("login", "status"), 204))  # the console answers 204, no body
                self.send_header("set-cookie", f"role={NAMES[b['username']]}")
                self.send_header("content-length", "0")
                self.end_headers()
                return None
            if self.path == "/search":
                good = self.headers.get("authorization") == f"Bearer {TOKEN}"
                body = over.get(("POST", "/search"), (200, {"status": "ok", "passages": [{"document": "limits.md", "text": "x"}]}))
                return self.send(*(body if good else (403, {"detail": "forbidden"})))
            self.send(404, {})

        def do_GET(self):
            role, key = self.role(), self.path
            if (role, key) in over:
                return self.send(*over[(role, key)])
            if key in over:
                return self.send(*over[key])
            if key in ALLOW:  # signed-in role gate, as the console's route table
                if role is None:
                    return self.send(401, {})
                return self.send(200 if role in ALLOW[key] else 403, OK[key] if role in ALLOW[key] else {"detail": "forbidden"})
            self.send(200, OK[key]) if key in OK else self.send(200, {}) if key == "/" else self.send(404, {})
    return H


@contextlib.contextmanager
def serve(over=None):
    over = over or {}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler(over))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    with tempfile.TemporaryDirectory() as d:
        roster = Path(d) / "demo-roster.md"
        rows = "\n".join(f"| {n} | {r} | | | {PW} | |" for n, r in NAMES.items())
        roster.write_text("| name | roles | staff_id | team | password | invite code |\n|---|---|---|---|---|---|\n" + rows + "\n")
        try:
            yield {"console": base, "roster": str(roster), "knowledge": base, "call_id": "c1", "call_token": TOKEN,
                   "studio": base, "caller": base, "langfuse": base}
        finally:
            srv.shutdown()


def login_status(base, origin):
    """Status of a login with the given Origin (None = no header), for tests of the Origin rule."""
    import httpx
    h = {"origin": origin} if origin else {}
    return httpx.post(f"{base}/api/login", json={"username": "x", "password": "x"}, headers=h, timeout=5).status_code
