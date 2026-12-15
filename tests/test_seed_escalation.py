"""escalation: queues and the routing mode through the console's /api/routing routes, against a real call-state app."""
import json
import shutil

import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import PW, Env
from seed_fixtures import ROOT, URL, seed  # noqa: F401  the fixture
from synapse import seedfile
from synapse.seeding import __main__ as cli, escalation
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState
from test_staff_escalation import STAFF, World

PACK = ROOT / "seed" / "sample-bank" / "escalation.json"


@pytest.fixture
def console(tmp_path, monkeypatch, seed):
    (tmp_path / "cs").mkdir()
    world = World(tmp_path / "cs", monkeypatch)
    cs = world.c

    def forward(req: httpx.Request) -> httpx.Response:  # the console's async client, answered by the in-process call-state
        r = cs.request(req.method, req.url.path, content=req.content, headers={k: v for k, v in req.headers.items() if k.startswith("x-staff") or k == "content-type"})
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": r.headers["content-type"]})

    http = httpx.AsyncClient(base_url="http://callstate.test:8803", transport=httpx.MockTransport(forward))
    env = Env(tmp_path, calls=CallsConfig(client=HttpCallState("http://callstate.test:8803", http, staff_token=STAFF)))
    cred = seed.root / ".secrets" / "seed" / "console.env"
    cred.parent.mkdir(parents=True, mode=0o700)
    seedfile.write_section(cred, "operator", [("user", "alice", PW)])
    seed.http = TestClient(env.app, base_url=URL, headers={}, raise_server_exceptions=False)
    seed.env["SEED_CONSOLE_URL"] = URL
    seed.world = world
    return seed


def stored(console):
    return {q.qid: q for q in console.world.app.state.escalation.store.queues()}


def test_queues_are_saved_then_a_second_run_changes_nothing(console):
    assert list(stored(console)) == ["general"]
    assert console("escalation", "--check") == 3 and "routing/queues: update" in console.text
    assert console("escalation", "--dry-run") == 3 and list(stored(console)) == ["general"]
    assert console("escalation") == 0 and "routing/queues: updated" in console.text
    q = stored(console)
    assert list(q) == ["cards", "disputes", "general"] and q["cards"].skills == ("cards",) and q["cards"].changed_by.startswith("adm-")
    assert console("escalation") == 0 and "routing/queues: unchanged" in console.text and "updated" not in console.text
    assert console("escalation", "--check") == 0
    assert console.world.app.state.escalation.routing().skill_fallback_s == 60
    assert PW not in console.text


def test_a_drifted_queue_is_found_and_put_back(console):
    console("escalation")
    eng = console.world.app.state.escalation
    doc = json.loads(PACK.read_text())
    doc["queues"][0]["ring_s"] = 99
    eng.save_routing({k: doc[k] for k in ("queues", "queue_map", "skill_fallback_s")}, actor="adm-0001", reason="drift")
    assert console("escalation", "--check") == 3
    assert console("escalation") == 0 and stored(console)["cards"].ring_s == 20
    assert console("escalation", "--check") == 0


def test_the_demo_default_queue_the_app_adds_is_neither_drift_nor_deleted(console):
    from synapse.escalation.store import default_queue
    store = console.world.app.state.escalation.store
    with store.tx():
        store.ensure_queue(default_queue("default", "Default"))
    assert console("escalation") == 0
    assert list(stored(console)) == ["cards", "default", "disputes", "general"]
    assert console("escalation", "--check") == 0 and console("escalation") == 0 and "default" in stored(console)


def test_the_routing_mode_is_set_from_the_data(console, tmp_path):
    pack = console.root / "seed" / "sample-bank"
    (console.root / "seed" / "sample-bank").unlink()
    shutil.copytree(ROOT / "seed" / "sample-bank", pack)
    doc = json.loads((pack / "escalation.json").read_text())
    doc["routing_mode"] = 1
    (pack / "escalation.json").write_text(json.dumps(doc))
    store = console.world.app.state.escalation.store
    assert console("escalation") == 0 and "routing/mode: updated" in console.text and store.setting("routing_mode") == 1
    assert console("escalation", "--check") == 0


def test_the_sample_pack_is_valid_by_the_engine_and_names_no_person():
    from synapse.escalation.settings import validate_routing
    doc = json.loads(PACK.read_text())
    validate_routing({k: doc[k] for k in ("queues", "queue_map", "skill_fallback_s")})
    assert not any(k in PACK.read_text() for k in ("adm-", "sup-", "agent-", "fd-", "su-", "password"))


def test_without_operator_credentials_nothing_is_attempted(seed, capsys):
    assert seed("escalation") == 2
    assert "run first: scripts/seed staff" in capsys.readouterr().err
