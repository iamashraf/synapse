"""A console app over temp flow and prompt roots, three signed-in users and a recording audit writer."""
import json

from fastapi.testclient import TestClient

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import add, publish, roots, two_published
from synapse.console.app import create_app
from synapse.console.flows_api import FlowsConfig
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

    def write(self, actor, action, resource, outcome, call_id=None, reason=None):
        if self.fail:
            raise OSError("disk full")
        self.rows.append(dict(actor=actor, action=action, resource=resource, outcome=outcome, call_id=call_id, reason=reason))


class Env:
    """app, audit rows, event log, and a signed-in client per role (`env.admin`, `.sup`, `.agent`)."""

    def __init__(self, tmp_path, seed=None, **cfg):
        self.root, self.prompts = roots(tmp_path)
        if seed == "one":
            add(self.root, self.prompts)
            publish(self.root, self.prompts, "v001")
        elif seed == "two":
            two_published(self.root, self.prompts)
        elif seed == "candidate":
            add(self.root, self.prompts)
        self.events, self.audit = [], Rows()
        self.cfg = FlowsConfig(root=self.root, prompts_root=self.prompts,
                               publish_event=lambda k, p: self.events.append((k, p)), **cfg)
        self.app = create_app(data_dir=tmp_path / "console", clock=Clock(), audit=self.audit, flows=self.cfg)
        for name, role in (("alice", "admin"), ("sam", "supervisor"), ("ann", "agent")):
            self.app.state.ctx.users.add_user(name, PW, role)
        self.admin, self.sup, self.agent = (self.session(n) for n in ("alice", "sam", "ann"))

    def session(self, name):
        c = TestClient(self.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
        assert c.post("/api/login", json={"username": name, "password": PW}).status_code == 204
        c.csrf = c.get("/api/me").json()["csrf"]
        c.h = {"X-CSRF-Token": c.csrf}
        c.id = c.get("/api/me").json()["user"]["id"]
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
