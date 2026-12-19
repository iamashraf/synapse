"""A console app over temp flow and prompt roots, three signed-in users and a recording audit writer."""
import json
import threading
from contextlib import contextmanager
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import add, publish, roots, two_published
from seeded import studio_catalogue
from synapse.console.app import create_app
from synapse.console.audit import REASONS
from synapse.console.callstate_client import CallStateDown
from synapse.console import calls_api
from synapse.console.calls_api import CallsConfig
from synapse.tracing import inject_headers
from synapse.console.flows_api import AdoptResult, FlowsConfig
from synapse.flow import loader
from synapse.flow.graphview import graph_view

PW = "correct horse battery"
HOST = "console.localhost:8900"
ORIGIN = "https://" + HOST


class Clock:
    t = 1_700_000_000.0

    def __call__(self):
        return self.t


class Rows:
    def __init__(self):
        self.rows, self.fail = [], False

    def write(self, actor, action, resource, outcome, call_id=None, reason=None, role=None):
        if self.fail:
            raise OSError("disk full")
        if reason is not None and reason not in REASONS:
            raise ValueError("reason must be one of the closed codes")
        self.rows.append(dict(actor=actor, action=action, resource=resource, outcome=outcome, call_id=call_id, reason=reason, **({"role": role} if role else {})))


class Env:
    """app, audit rows, event log, and a signed-in client per role (`env.admin`, `.sup`, `.agent`)."""

    def __init__(self, tmp_path, seed=None, calls=None, tools=None, retrieval=None, audit=None, answers=None, documents=None, sim=None, **cfg):
        self.root, self.prompts = roots(tmp_path)
        if seed == "one":
            add(self.root, self.prompts)
            publish(self.root, self.prompts, "v001")
        elif seed == "two":
            two_published(self.root, self.prompts)
        elif seed == "candidate":
            add(self.root, self.prompts)
        if not cfg.pop("fail_closed", False):
            cfg.setdefault("adopt", lambda flow, version: AdoptResult(True))
        self.events, self.audit = [], audit or Rows()
        if retrieval is not None and retrieval.catalogue is None:
            retrieval.catalogue = studio_catalogue
        cfg.setdefault("catalogue", studio_catalogue)
        self.cfg = FlowsConfig(root=self.root, prompts_root=self.prompts,
                               publish_event=lambda k, p: self.events.append((k, p)), **cfg)
        self.app = create_app(data_dir=tmp_path / "console", clock=Clock(), audit=self.audit, flows=self.cfg, calls=calls, tools=tools, retrieval=retrieval, answers=answers, documents=documents, sim=sim)
        self.clock = self.app.state.ctx.sessions.clock
        for name, role in (("alice", "admin"), ("sam", "supervisor"), ("ann", "agent")):
            self.app.state.ctx.users.add_user(name, PW, role)
        self.admin, self.sup, self.agent = (self.session(n) for n in ("alice", "sam", "ann"))

    def session(self, name):
        c = TestClient(self.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
        assert c.post("/api/login", json={"username": name, "password": PW}).status_code == 204
        c.csrf = c.get("/api/me").json()["csrf"]
        c.h = {"X-CSRF-Token": c.csrf}
        me = c.get("/api/me").json()["user"]
        c.id, c.staff_id = int(me["id"]), me["staff_id"]
        return c

    def tree(self):
        """Every file under the flows root with its bytes: what 'nothing was stored' compares."""
        return {str(p.relative_to(self.root)): p.read_bytes() for p in sorted(self.root.rglob("*")) if p.is_file()}


def example_graph(**top):
    g = graph_view(loader.load_text(EXAMPLE, fmt="yaml"))
    g.update(top)
    return g


def draft(c, graph, base, layout=None, name="lost_card_line"):
    body = {"graph": graph, "base": base}
    if layout is not None:
        body["layout"] = layout
    return c.post(f"/api/flows/{name}/drafts", json=body, headers=c.h)


PIN, CARD, TOKEN, CUST = "1234", "4929 3847 5566 7788", "tok_live_9f8e7d6c5b4a3210", "cust_48213"
PLANTED = (PIN, CARD, CARD.replace(" ", ""), TOKEN, CUST, "48213")
CALL = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
CALL2 = "0f9e8d7c6b5a49382716f5e4d3c2b1a0"
TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
SAY = f"my pin is {PIN} and card {CARD}, token {TOKEN}, {CUST}"


SECRET = "stafftok_" + "Zq7" * 12
URL = "http://callstate.test:8803"


def staff_file(tmp_path, secret=SECRET, mode=0o600, name="staff_token"):
    p = tmp_path / name
    p.write_text(secret)
    p.chmod(mode)
    return str(p)


def fake_ref(cid: str) -> str:
    """A stable fake opaque ref for a bank id: its digits as letters (0 -> b ... 9 -> k), padded to the real ref's length."""
    return "cus_" + "".join(chr(98 + int(d)) for d in cid[1:]).rjust(30, "z")


class FakeCallState:
    """The call-state staff routes, in memory. Everything it returns is deliberately UNMASKED."""

    def __init__(self):
        self.calls, self.events_log, self.seq = {}, [], 0
        self.down = self.garbage = self.fail_get = False
        self.gap_before = 0
        self.requests, self.traceparents = [], []
        self.verified, self.lines_map = True, {}
        self.studio_shadowed = {}
        self.actions, self.call_refusals_map, self.refusal_rows, self.explain_map = {}, {}, {"items": []}, {}
        self.usage = {"running": {}, "items": []}
        self.health = {"items": []}
        self.monitor_data = {"server_time": "2026-11-14T09:30:00Z", "members": [], "queues": [], "waiting": [], "alerts": [], "truncated": False}

    def _go(self, what):
        self.requests.append(what)
        self.traceparents.append(inject_headers({}).get("traceparent"))
        if self.down:
            raise CallStateDown(f"connection refused for pin {PIN}")
        if self.garbage:
            raise CallStateDown("bad json")

    async def customer_ref(self, body):
        """The ref store: a fixed fake ref per bank id (fake_ref). Not counted in `requests`, so call counts stay the action's."""
        if getattr(self, "ref_down", False):
            raise CallStateDown("ref store down")
        if "customer_id" in body:
            return {"ref": fake_ref(body["customer_id"]) if body["customer_id"] not in getattr(self, "unknown_ids", ()) else None}
        cid = next((c for c in getattr(self, "known_ids", ()) if fake_ref(c) == body["ref"]), None)
        return None if cid is None else {"ref": body["ref"], "customer_id": cid, "display_name": "Demo Person", "status": "active"}

    def emit(self, kind, id, **data):
        self.seq += 1
        self.events_log.append({"seq": self.seq, "kind": kind, "id": id, "trace_id": self.calls[id]["trace_id"],
                                "at": f"2026-11-13T16:31:{self.seq:02d}Z", "data": data})

    def start(self, id=CALL, trace_id=TRACE, line="main", channel="voice"):
        self.calls[id] = {"id": id, "channel": channel, "line": line, "flow": "lost_card_line", "version": "v001", "step": "front",
                          "step_type": "agent", "agent": "triage", "tier": "unverified", "state": "live",
                          "started_at": "2026-11-13T16:31:00Z", "step_entered_at": "2026-11-13T16:31:00Z",
                          "trace_id": trace_id, "transcript": [], "path": [], "graph_ref": {"flow": "lost_card_line", "version": "v001", "source": "flows"},
                          "ended_reason": None, "ended_at": None, "handled_by": []}
        self.emit("call.started", id, line=line, flow="lost_card_line", version="v001", channel=channel)

    def step(self, id, step, event, step_type="agent"):
        c = self.calls[id]
        c.update(step=step, step_type=step_type, step_entered_at="2026-11-13T16:31:30Z")
        c["path"].append({"step": step, "event": event, "at": "2026-11-13T16:31:30Z"})
        self.emit("call.step", id, step=step, event=event)

    def say(self, id, who, text):
        self.calls[id]["transcript"].append({"at": "2026-11-13T16:31:40Z", "who": who, "text": text})
        self.emit("call.transcript", id, who=who, text=text)

    def end(self, id, reason="hangup"):
        self.calls[id].update(state="ended", ended_reason=reason, ended_at="2026-11-13T16:33:05Z")
        self.emit("call.ended", id, reason=reason)

    def scenario(self, id=CALL):
        """starts, steps twice, speaks a line with every planted value, ends"""
        self.start(id)
        self.step(id, "verify", "caller_ready")
        self.step(id, "block", "verified")
        self.say(id, "caller", SAY)
        self.end(id)

    async def list_calls(self, state="live", limit=50, overview=False):
        self._go(("list", state))
        rows = [c for c in self.calls.values() if state == "all" or c["state"] == state]
        out = [{k: v for k, v in c.items() if k not in ("transcript", "path", "graph_ref", "ended_reason", "ended_at")} for c in rows][:limit]
        wall = getattr(self, "wall_rows", {})  # call id -> its call-state wall row (callstate/overview.py)
        return [{**i, "overview": wall.get(i["id"], {}), "ended_at": c["ended_at"]} for i, c in zip(out, rows)] if overview else out

    async def get_call(self, id):
        self._go(("get", id))
        if self.fail_get:
            raise CallStateDown("get failed")
        return self.calls.get(id)

    async def call_actions(self, id):
        self._go(("actions", id))
        return self.actions.get(id) if id in self.calls else None

    async def desk(self, method, path, staff_id, body=None, role=None):
        self.desk_calls = [*getattr(self, "desk_calls", []), (method, path, staff_id, body, role)]
        if getattr(self, "desk_fail", None):
            raise self.desk_fail
        return {}

    async def call_refusals(self, id):
        self._go(("refusals", id))
        return self.call_refusals_map.get(id) if id in self.calls else None

    async def call_explain(self, id):
        self._go(("explain", id))
        return self.explain_map.get(id, {"items": [], "truncated": False}) if id in self.calls else None

    async def refusals(self, limit):
        self._go(("refusals_all", limit))
        return self.refusal_rows

    async def prompt_usage(self, call_id=None):
        self._go(("prompt_usage", call_id))
        return self.usage

    async def health_calls(self):
        self._go(("health_calls",))
        return self.health

    async def events(self, after=None, limit=200):
        self._go(("events", after))
        if after is None:
            return {"items": [], "next": self.seq, "gap": False}
        if after < self.gap_before:
            return {"items": [], "next": self.seq, "gap": True}
        items = [e for e in self.events_log if e["seq"] > after][:limit]
        return {"items": items, "next": items[-1]["seq"] if items else after, "gap": False}

    async def monitor(self):
        self._go(("monitor",))
        return self.monitor_data

    def transport(self, secret=SECRET, status=None):
        """call-state's HTTP face over this fake: 401 without the right X-Staff-Token, `status` forces an answer."""
        self.seen = []

        async def handler(req: httpx.Request) -> httpx.Response:
            self.seen.append((req.url.host, req.headers.get("x-staff-token")))
            if status:
                return httpx.Response(status, json={"detail": "x"})
            if req.headers.get("x-staff-token") != secret:
                return httpx.Response(401, json={"detail": "unauthorized"})
            p, q = req.url.path, dict(req.url.params)
            try:
                if p == "/staff/calls":
                    return httpx.Response(200, json={"items": await self.list_calls(q.get("state", "live"))})
                if p == "/staff/events":
                    return httpx.Response(200, json=await self.events(int(q["after"]) if "after" in q else None))
                if p.startswith("/staff/calls/"):
                    c = await self.get_call(p.rsplit("/", 1)[1])
                    return httpx.Response(200, json=c) if c else httpx.Response(404, json={})
                return httpx.Response(200, json=await self.reload_flows())
            except CallStateDown:
                return httpx.Response(503, json={"detail": "down"})
        return httpx.MockTransport(handler)

    async def reload_flows(self):
        self._go(("reload",))
        return {"verified": self.verified, "set_sha": "0" * 64, "head": "x", "lines": self.lines_map,
                "studio_shadowed": self.studio_shadowed}

    adopted = reload_flows


def calls_env(tmp_path, seed=None, ring_size=1000, queue_size=256, max_total=50, **kw):
    cs = FakeCallState()
    env = Env(tmp_path, seed, calls=CallsConfig(client=cs, poll_interval=0.02, ping_interval=0.1, tick=0.05,
                                                ring_size=ring_size, queue_size=queue_size, max_total=max_total), **kw)
    env.cs = cs
    return env


def staff_env(tmp_path, cs, token_file, status=None, secret=SECRET, **kw):
    """An env whose call-state client speaks HTTP (with the staff header rules) to `cs`."""
    from synapse.console.callstate_client import HttpCallState
    http = httpx.AsyncClient(base_url=URL, transport=cs.transport(secret, status))
    client = HttpCallState(URL, http, staff_token_file=token_file)
    env = Env(tmp_path, calls=CallsConfig(client=client, poll_interval=0.02, ping_interval=0.1, tick=0.05, **kw))
    env.cs, env.client = cs, client
    return env


@contextmanager
def first_pass_done(passes=2):
    """Yields an Event set when a stream's loop starts its `passes`-th pass. The second pass starts after the first has
    drained and sent everything queued at the start (a stream rechecks the session before each pass), so ending it
    then loses no frame. Passes come one per tick when idle, so `passes` also bounds the time from below."""
    seen, done, real = [], threading.Event(), calls_api.signed_in

    def counted(*a):
        seen.append(1)
        if len(seen) >= passes:
            done.set()
        return real(*a)
    with mock.patch.object(calls_api, "signed_in", counted):
        yield done
