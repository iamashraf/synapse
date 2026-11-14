"""Saves the raw JSON bodies the gateway serves (the wire dump) so the console's real parsers can be run on them.

Only names from a fixed set plus validated ids/event names are used as file names, and a body containing a secret is never written."""
import json
import os
import re
import threading
from pathlib import Path

import httpx

NAME = re.compile(r"^[a-z][a-z0-9._-]{0,40}$")
HEX32 = re.compile(r"^[0-9a-f]{32}$")
FIXED = {"me", "health", "calls"}


class Wire:
    def __init__(self, directory: Path, secrets: list[str]):
        self.dir, self.secrets = Path(directory), [s for s in secrets if s]
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.seen: set[str] = set()

    def file_name(self, kind: str, key: str = "") -> str:
        if kind in FIXED and not key:
            return f"{kind}.json"
        if kind == "call" and HEX32.match(key):
            return f"call-{key}.json"
        if kind == "sse" and NAME.match(key):
            return f"sse-{key}.json"
        if kind == "error" and re.fullmatch(r"[1-5]\d\d-[a-z][a-z0-9_.-]{0,40}", key):
            return f"error-{key}.json"
        raise ValueError("bad wire file name")

    def save(self, kind: str, key: str, body) -> str | None:
        """Writes the body once per name; returns the file name, or None when this name was already saved."""
        name = self.file_name(kind, key)
        text = json.dumps(body, indent=2)
        if any(s in text for s in self.secrets):
            raise ValueError(f"a secret is in {name}; not written")
        if name in self.seen:
            return None
        self.seen.add(name)
        fd = os.open(self.dir / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        return name


def save_error(wire: Wire, r: httpx.Response) -> None:
    """A gateway error body ({"error": {"code": ...}}) goes to error-<status>-<code>.json; 404/405 mean the route is absent."""
    if r.status_code in (404, 405) or r.status_code < 400:
        return
    try:
        code = r.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return
    if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_.-]{0,40}", code):
        wire.save("error", f"{r.status_code}-{code}", r.json())


def fetch(c: httpx.Client, wire: Wire, report, kind: str, path: str, key: str = "", **params):
    """GET a route and save its body. Returns the parsed body, or None when it was absent or failed."""
    name = wire.file_name(kind, key)
    r = c.get(path, params=params)
    if r.status_code in (404, 405):
        report.add(f"wire {name}", "NOT YET", f"{path}, owner gateway synapse-42")
        print(f"NOT YET: wire {name} ({path}, owner gateway synapse-42)")
        return None
    if not 200 <= r.status_code < 300:
        save_error(wire, r)
        report.add(f"wire {name}", "FAIL", f"status {r.status_code}")
        return None
    body = r.json()
    if kind == "me" and "csrf" in body:
        wire.secrets.append(str(body["csrf"]))  # a later body that echoes it is refused
        body = {**body, "csrf": "x"}
    wire.save(kind, key, body)
    report.add(f"wire {name}", "PASS")
    return body


def wrong_password_login(c: httpx.Client, wire: Wire, report, name: str, origin: str, token) -> None:
    """One deliberate login with a generated wrong password, to get the real 401 body."""
    r = c.post("/api/login", headers={"Origin": origin}, json={"username": name, "password": "Wrong-" + token(12)})
    save_error(wire, r)
    report.add("wire error-401 (wrong password)", "PASS" if r.status_code == 401 else "FAIL", f"status {r.status_code}")


def parse_sse(lines):
    """text/event-stream: event:/id:/data: lines, a blank line ends an event. Yields (event, id, data) with data parsed as JSON."""
    ev, eid, data = "message", "", []
    for line in lines:
        if line == "":
            if data:
                text = "\n".join(data)
                try:
                    yield ev, eid, ({} if text.strip() == "" else json.loads(text))
                except ValueError:
                    pass
            ev, eid, data = "message", "", []
        elif line.startswith(":"):
            continue
        else:
            field, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field == "event":
                ev = value
            elif field == "id":
                eid = value
            elif field == "data":
                data.append(value)


def save_events(wire: Wire, events, saved: list[str]) -> list[str]:
    for ev, eid, data in events:
        if NAME.match(ev) and wire.save("sse", ev, {"event": ev, "id": eid, "data": data}):
            saved.append(ev)
    return saved


def capture_sse(c: httpx.Client, wire: Wire, report, stop: threading.Event, seconds: float = 10, transport=None) -> None:
    """Reads /api/events for at most `seconds` or until `stop` is set (run it in a thread while the call is played).
    Once a 200 arrived, any transport error is the normal end (we close the response, or the idle stream times out)."""
    name, saved, status = "wire sse-*.json", [], None
    # read timeout above the gateway's 15 s ping, so an idle but healthy stream is not cut early
    with httpx.Client(base_url=c.base_url, cookies=c.cookies, transport=transport, timeout=httpx.Timeout(5, read=max(seconds + 1, 20))) as s:
        try:
            with s.stream("GET", "/api/events") as r:
                status = r.status_code
                if status in (404, 405):
                    report.add(name, "NOT YET", "/api/events, owner gateway synapse-42")
                    print("NOT YET: wire sse-*.json (/api/events, owner gateway synapse-42)")
                    return
                if status == 429:
                    report.add(name, "FAIL", "status 429 too_many_streams")
                    return
                if status != 200:
                    report.add(name, "FAIL", f"status {status}")
                    return
                threading.Thread(target=lambda: (stop.wait(seconds), r.close()), daemon=True).start()  # ends the read
                save_events(wire, parse_sse(r.iter_lines()), saved)
        except httpx.TransportError as e:
            if status != 200:
                report.add(name, "FAIL", f"{type(e).__name__}, status {status}")
                return
    if saved:
        report.add(name, "PASS", f"{len(saved)} event types")
    else:
        report.add(name, "NOT YET", "wire sse-* (no event seen)")
        print("NOT YET: wire sse-* (no event seen)")
