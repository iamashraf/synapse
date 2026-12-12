"""The staff id is the one person key across services: its shape is disjoint from login names and from service actors."""
import pytest

from console_fixtures import PW
from synapse.console.store import PREFIX, init, tx
from synapse.console.users import Users
from synapse.ids import SERVICE_ACTORS, STAFF_ID


def test_grammar_covers_every_role_prefix_and_nothing_else():
    for p in PREFIX.values():
        assert STAFF_ID.fullmatch(f"{p}-0001") and STAFF_ID.fullmatch(f"{p}-12345678")
    for bad in ("adm-1", "adm-123456789", "Adm-0001", "adm_0001", "boss-0001", "adm-0001x", "x adm-0001", "alice", ""):
        assert not STAFF_ID.fullmatch(bad), bad


def test_service_actors_are_not_staff_ids_and_match_the_studio_constants():
    from synapse.studio.ops import PROPOSER
    from synapse.studio.seed import SEED_ACTOR
    from synapse.studio.service import WORKER
    assert {PROPOSER, SEED_ACTOR.user, WORKER} <= SERVICE_ACTORS
    assert not any(STAFF_ID.fullmatch(a) for a in SERVICE_ACTORS)


@pytest.fixture
def users(tmp_path):
    return Users(init(tmp_path / "d"))


@pytest.mark.parametrize("name", ["adm-0002", "ADM-0002", " agent-00031 ", "su-0001", *sorted(SERVICE_ACTORS), "Seed"])
def test_user_create_refuses_a_staff_id_shape_or_service_actor(users, name):
    with pytest.raises(ValueError):
        users.add_user(name, PW, "admin")
    with pytest.raises(ValueError):
        users.create_invited(name, "admin")


def test_startup_refuses_a_store_that_holds_a_staff_id_shaped_name(tmp_path):
    d = tmp_path / "d"
    path = init(d)
    with tx(path) as c:
        c.execute("INSERT INTO users(name, role, pwhash, created_at, staff_id, roles) VALUES('adm-0009','admin','',0,'adm-0001','admin')")
    with pytest.raises(RuntimeError, match="adm-0009"):
        init(d)


@pytest.mark.parametrize("form", ["alice", "Adm-0101", "adm-101", "improvement-loop", "seed", "studio-assistant"])
def test_a_name_form_at_the_studio_is_refused_and_writes_no_per_person_state(tmp_path, monkeypatch, form):
    """The assistant's daily token cap and the one-open-proposal check key on the person: a name must never become a
    key (it would start its own count), so the seam refuses it before any such state is written."""
    from test_studio_service import BASE, NOW, Env
    env = Env(tmp_path, monkeypatch)
    env.port.heartbeat()
    r = env.http.request("POST", BASE + "/assistant/sessions", headers={"x-peer": "staff-gateway", "x-test-staff": f"{form};admin;{NOW}"})
    assert r.status_code == 401, (form, r.text)
    store = env.app.state.studio.store
    keys = [k for (k,) in store._db.execute("SELECT key FROM meta WHERE key LIKE 'assistant_day:%'")]
    assert keys == [] and store._db.execute("SELECT COUNT(*) FROM assistant_sessions").fetchone() == (0,)
    ok = env.staff("POST", "/assistant/sessions")
    assert ok.status_code in (200, 201), ok.text  # the same route takes the staff id form


def test_one_staff_id_is_accepted_by_the_studio_seam_and_by_call_state(tmp_path, monkeypatch):
    """The console builds the id once; the studio's GatewayStaff and call-state's X-Staff-Id both parse it with the same STAFF_ID."""
    from types import SimpleNamespace
    from synapse.studio.api.staff import GATEWAY, HEADER, GatewayStaff
    from test_staff_escalation import World
    u = Users(init(tmp_path / "d"))
    u.add_user("alice", PW, "agent")
    sid = u.get_any(u.find("alice")).staff_id
    w = World(tmp_path, monkeypatch)
    req = SimpleNamespace(scope={"state": {"peer": GATEWAY}}, headers={HEADER: f"{sid};admin;"})
    assert GatewayStaff().subject(req).user == sid
    assert w.c.put("/staff/presence", json={"state": "ready"}, headers=w.h(sid)).status_code == 200
    for form in ("alice", "Alice", sid.upper()):
        req.headers = {HEADER: f"{form};admin;"}
        assert GatewayStaff().subject(req) is None
        assert w.c.put("/staff/presence", json={"state": "ready"}, headers=w.h(form)).status_code == 400
