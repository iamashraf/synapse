"""Saves the raw JSON bodies the gateway serves (the wire dump) so the console's real parsers can be run on them.

Only names from a fixed set plus validated ids/event names are used as file names, and a body containing a secret is never written."""
import json
import os
import re
import threading
import time
from pathlib import Path

import httpx

NAME = re.compile(r"^[a-z][a-z0-9._-]{0,40}$")
HEX32 = re.compile(r"^[0-9a-f]{32}$")
FIXED = {"me", "health", "calls", "flows", "lines", "catalogue", "flows-draft", "flows-publish", "lines-bind", "staff-flows-adopted"}
FLOW = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
VERSION = re.compile(r"^v[0-9]{3}$")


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
        if kind == "flow" and FLOW.match(key):
            return f"flow-{key}.json"
        if kind == "flowver" and re.fullmatch(r"([a-z][a-z0-9_]{0,40}):(v[0-9]{3})", key):
            return f"flow-{key.replace(':', '-')}.json"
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
    try:
        body = r.json()
    except ValueError:  # e.g. an HTML fallback page where the route is absent
        report.add(f"wire {name}", "FAIL", f"status {r.status_code}, body is not JSON")
        return None
    if kind == "me" and "csrf" in body:
        wire.secrets.append(str(body["csrf"]))  # a later body that echoes it is refused
        body = {**body, "csrf": "x"}
    wire.save(kind, key, body)
    report.add(f"wire {name}", "PASS")
    return body


def fetch_flows(c: httpx.Client, wire: Wire, report) -> None:
    """flows.json, then the first flow that has versions (flow-<name>.json) and its oldest and newest version."""
    body = fetch(c, wire, report, "flows", "/api/flows")
    items = body.get("items", []) if isinstance(body, dict) else []
    for f in items:
        name = f.get("name", "")
        vers = sorted(v.get("version", "") for v in f.get("versions", []))
        if FLOW.match(name) and vers:
            fetch(c, wire, report, "flow", f"/api/flows/{name}", name)
            for v in dict.fromkeys((vers[0], vers[-1])):  # one fetch when oldest == newest
                if VERSION.match(v):
                    fetch(c, wire, report, "flowver", f"/api/flows/{name}/versions/{v}", f"{name}:{v}")
            return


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


def _tee(events, out: list, times: list | None = None):
    for e in events:
        out.append(e)
        if times is not None:
            times.append(time.monotonic())
        yield e


def _raw(lines, buf: bytearray):
    """Passes lines through, keeping the first 300 bytes for the no-event diagnostic."""
    for ln in lines:
        if len(buf) < 300:
            buf += (ln + "\n").encode()[: 300 - len(buf)]
        yield ln


def capture_sse(c: httpx.Client, wire: Wire, report, stop: threading.Event, seconds: float = 10, transport=None, seen: dict | None = None) -> None:
    """Reads /api/events for at most `seconds` or until `stop` is set (run it in a thread while the call is played).
    Once a 200 arrived, any transport error is the normal end (we close the response, or the idle stream times out).
    `seen` (optional) receives {"status": <http status>, "events": [(event, id, data), ...]} for the summary steps."""
    name, saved, status = "wire sse-*.json", [], None
    seen = {} if seen is None else seen
    seen.update(status=None, events=[], times=[])
    started, ctype, raw = time.monotonic(), "", bytearray()
    # read timeout above the gateway's 15 s ping, so an idle but healthy stream is not cut early
    with httpx.Client(base_url=c.base_url, cookies=c.cookies, transport=transport, timeout=httpx.Timeout(5, read=max(seconds + 1, 20))) as s:
        try:
            with s.stream("GET", "/api/events") as r:
                status = seen["status"] = r.status_code
                ctype = r.headers.get("content-type", "")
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
                save_events(wire, _tee(parse_sse(_raw(r.iter_lines(), raw)), seen["events"], seen["times"]), saved)
        except (httpx.TransportError, httpx.StreamClosed) as e:  # StreamClosed: the closer thread won the race to the first read
            if status != 200:
                report.add(name, "FAIL", f"{type(e).__name__}, status {status}")
                return
    if saved:
        report.add(name, "PASS", f"{len(saved)} event types")
    else:
        why = f"wire sse-* (no event seen); status {status}, content-type {ctype!r}, first bytes {bytes(raw)!r}, open {time.monotonic() - started:.1f}s"
        report.add(name, "NOT YET", why)
        print("NOT YET: " + why)


KINDS = ("call.started", "call.step", "call.transcript", "call.ended")


def sse_summary(report, seen: dict, call_id: str) -> None:
    """One row: events per kind for the played call (the payload's `id` is the call id) and the event id range."""
    if seen.get("status") != 200:
        return  # capture_sse already reported 404/429/other
    events = seen["events"]
    if not events:
        report.add("SSE events seen", "NOT YET", "no event seen")
        return
    mine = [e for e in events if isinstance(e[2], dict) and e[2].get("id") == call_id]
    n = {k: sum(1 for e in mine if e[0] == k) for k in KINDS}
    if seen.get("end_at") and seen.get("times"):
        line_t = ", ".join(f"{e[0]}@{t - seen['end_at']:+.1f}s" for e, t in zip(events, seen["times"]) if isinstance(e[2], dict) and e[2].get("id") == call_id)
        print("SSE event time vs /end: " + (line_t or "none for the call"))
    ids = [int(e[1]) for e in events if e[1].isdigit()]
    line = "SSE events seen: " + " ".join(f"{k}={v}" for k, v in n.items()) + (f" (ids {min(ids)}..{max(ids)})" if ids else "")
    missing = [k for k, v in n.items() if not v]
    report.add(line, "FAIL" if missing else "PASS", f"missing {', '.join(missing)}" if missing else "")
    print(line)


def sse_live(report, seen: dict, call_id: str) -> None:
    """PASS when the first call.step or call.transcript event of the call arrived at least 1 s before /end was called."""
    step = "SSE events arrive while the call is live"
    if seen.get("status") != 200 or not seen.get("end_at"):
        return
    offs = [(e[0], t - seen["end_at"]) for e, t in zip(seen["events"], seen.get("times", []))
            if isinstance(e[2], dict) and e[2].get("id") == call_id]
    live = [o for k, o in offs if k in ("call.step", "call.transcript")]
    note = ", ".join(f"{k}@{o:+.1f}s" for k, o in offs)
    if live and min(live) <= -1:
        report.add(step, "PASS", f"first live event {min(live):+.1f}s before /end")
    else:
        report.add(step, "FAIL", "no call.step or call.transcript event 1 s or more before /end; " + (note or "no event for the call"))


def _read(c: httpx.Client, headers: dict, want, seconds: float, transport) -> tuple[int | None, list]:
    """One bounded stream: events until want(events) is true or `seconds` pass. The stream is closed before returning."""
    events, status = [], None
    with httpx.Client(base_url=c.base_url, cookies=c.cookies, transport=transport, timeout=httpx.Timeout(5, read=seconds + 1)) as s:
        try:
            with s.stream("GET", "/api/events", headers=headers) as r:
                status = r.status_code
                if status != 200:
                    return status, events
                timer = threading.Timer(seconds, r.close)
                timer.start()
                try:
                    for e in parse_sse(r.iter_lines()):
                        events.append(e)
                        if want(events):
                            break
                finally:
                    timer.cancel()
        except httpx.TransportError:
            pass  # the bounded close, or the idle stream timing out: what was read counts
    return status, events


def sse_resume(c: httpx.Client, wire: Wire, report, seen: dict, seconds: float = 5, transport=None) -> None:
    """Reconnect with Last-Event-ID (first captured id), then with a stale id. Call after the capture stream is closed.
    Real rule (gateway events.py): an id inside the ring replays the later events; an id older than the ring or
    newer than the newest id gives one `reset` ({}, no id), also an unreadable id."""
    step = "SSE resume with Last-Event-ID"
    if seen.get("status") != 200 or not seen.get("events"):
        report.add(step, "NOT YET", "no captured event to resume from")
        return
    ids = [(int(e[1]), e) for e in seen["events"] if e[1].isdigit()]
    if not ids:
        report.add(step, "NOT YET", "no captured event with an id")
        return
    first = ids[0][0]
    after = [i for i, _ in ids if i > first]
    status, got = _read(c, {"Last-Event-ID": str(first)}, lambda ev: ev[0][0] == "reset" or len([e for e in ev if e[1].isdigit()]) >= len(after), seconds, transport)
    if status != 200:
        report.add(step, "FAIL", f"status {status}")
    elif not got:
        report.add(step, "NOT YET" if not after else "FAIL", "no event seen" if not after else "nothing replayed")
    elif got[0][0] == "reset":
        report.add(step, "PASS", f"reset seen after id {first}")
    else:
        got_ids = [int(e[1]) for e in got if e[1].isdigit()]
        ok = got_ids and all(i > first for i in got_ids) and got_ids == sorted(set(got_ids)) and got_ids[:len(after)] == after[:len(got_ids)]
        report.add(step, "PASS" if ok else "FAIL", f"replayed {len(got_ids)} events after id {first}" if ok else f"events at or before id {first} replayed, or out of order, without a reset")
    save_events(wire, got, [])
    step = "SSE reset on a stale Last-Event-ID (id 999999999, newer than the newest; the gateway answers reset {})"
    status, got = _read(c, {"Last-Event-ID": "999999999"}, lambda ev: True, seconds, transport)
    ok = status == 200 and got and got[0][0] == "reset" and got[0][2] == {}
    report.add(step, "PASS" if ok else "FAIL", "" if ok else f"status {status}, first event {got[0][0] if got else 'none'}")
    save_events(wire, got, [])
