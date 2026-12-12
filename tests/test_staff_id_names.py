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
