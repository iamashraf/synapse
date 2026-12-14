"""The worker's side of the studio service: the queue and the port over HTTP. It holds a bearer token (a file path from the
environment, read at start) or a client certificate; it never holds a key to anything else, Langfuse's included (its spans go
to the operators' collector, which holds that key)."""
from urllib.parse import quote

import httpx

from synapse import tracing
from synapse.studio.assistant import tools
from synapse.studio.assistant.store import Session
from synapse.studio.assistant.tools import ToolResult
from synapse.studio.assistant.worker import Job
from synapse.studio.routes import BASE

TIMEOUT = httpx.Timeout(10.0, connect=3.0)


class Studio:
    """One httpx client. A bad status or a body that is not JSON raises httpx.HTTPError; the text never travels on."""

    def __init__(self, client: httpx.Client):
        self._c = client

    def post(self, path: str, body: dict):
        r = self._c.post(BASE + path, json=body, headers=tracing.inject_headers({}))
        r.raise_for_status()
        try:
            return r.json()
        except ValueError:
            raise httpx.DecodingError("body is not JSON") from None


class HttpQueue:
    def __init__(self, studio: Studio):
        self._s = studio
        self._attempt: dict[str, int] = {}

    def claim(self, kind: str, *, identity: str) -> Job | None:  # identity is the peer's: the service reads it from the connection
        j = self._s.post("/jobs/claim", {"kind": kind})["job"]
        if j is None:
            return None
        self._attempt[j["id"]] = j["attempt"]
        return Job(j["id"], j["session"], j["message_id"], j["attempt"])

    def report(self, job_id: str, status: str) -> None:
        body = {"status": status}
        if job_id in self._attempt:
            body["attempt"] = self._attempt.pop(job_id)
        self._s.post(f"/jobs/{job_id}/report", body)


class HttpPort:
    def __init__(self, studio: Studio):
        self._s = studio

    def _op(self, op: str, *args):
        return self._s.post(f"/assistant/port/{op}", {"args": list(args)})["result"]

    def session(self, sid):
        r = self._op("session", sid)
        return None if r is None else Session(**r)

    def history(self, sid):
        return self._op("history", sid)

    def state_note(self, sid):
        return self._op("state_note", sid)

    def call_tool(self, sid, name, args):
        r = self._s.post(f"/assistant/tools/{quote(tools.wire_name(name)[:64], safe="")}", {"session": sid, "args": args})
        return ToolResult(r["ok"], r["data"], r["code"])

    def add_message(self, sid, role, payload):
        return self._op("add_message", sid, role, payload)

    def add_usage(self, sid, tokens, turns):
        return Session(**self._op("add_usage", sid, tokens, turns))

    def daily_tokens(self, user):
        return self._op("daily_tokens", user)

    def set_status(self, sid, status):
        self._op("set_status", sid, status)

    def staged_since(self, sid, message_id):
        return self._op("staged_since", sid, message_id)

    def answered_since(self, sid, message_id):
        return self._op("answered_since", sid, message_id)

    def heartbeat(self):
        self._op("heartbeat")

