"""The seed agents are released through the studio's own ops, never written as rows: an empty studio gets all four live,
and a second run changes nothing."""
import pytest

from synapse.studio import bundle, seed
from synapse.studio.audit import StudioAudit
from synapse.studio.ops import Studio
from synapse.studio.service import make_validators
from synapse.studio.store import Store
from test_studio_api_foundation import Chain

NAMES = {"front_door", "lost_card", "products_loans", "general_help"}
OPS = ["studio.submit", "studio.gate", "studio.promote_test", "studio.activate"]


@pytest.fixture
def studio(tmp_path):
    store = Store(tmp_path / "studio.db")
    s = Studio(store, StudioAudit(Chain()), make_validators(store), lambda: bundle.store_activeset(store))
    yield s
    store.close()


def audited(s) -> list[tuple[str, str]]:
    """(action, ref) of each op the studio carried out, from its audit chain."""
    return [(e.action, e.ref) for e in s.audit.chain.rows if e.kind == "outcome" and e.decision == "ok"]


def test_an_empty_studio_gets_every_seed_agent_live_through_the_ops(studio):
    out = seed.seed(studio)
    assert set(out) == NAMES and all(v == "v001" for v in out.values())
    for name in NAMES:
        v = studio.store.active_version("agent", name)
        assert v is not None and v.created_by == "seed"
        assert studio.store.test_pointer("agent", name).version == v.version
    a = bundle.store_activeset(studio.store)
    assert set(a.agents) == NAMES


def test_the_seed_never_writes_rows_directly(studio):
    seed.seed(studio)
    rows = audited(studio)
    for name in NAMES:
        mine = [action for action, ref in rows if ref and ref.split("@")[0] == f"block:{name}"]
        assert [x for x in mine if x in OPS] == OPS, (name, mine)


def test_a_second_run_changes_nothing(studio):
    seed.seed(studio)
    before = audited(studio)
    assert seed.seed(studio) == {n: None for n in sorted(NAMES)}
    assert audited(studio) == before


def test_a_missing_seed_folder_is_an_error(tmp_path, studio):
    with pytest.raises(FileNotFoundError):
        seed.seed(studio, root=tmp_path)


def test_a_candidate_with_this_body_under_a_later_candidate_is_gated_again_not_drafted_twice(studio):
    seed.seed(studio)
    a = {**seed.seed_bodies()["lost_card"], "title": "First"}
    b = {**a, "title": "Second"}
    first, _ = seed._stage(studio, "lost_card", a, seed.SEED_ACTOR, "agent")
    seed._stage(studio, "lost_card", b, seed.SEED_ACTOR, "agent")
    again, _ = seed._stage(studio, "lost_card", a, seed.SEED_ACTOR, "agent")
    assert again.version == first.version


def _console_release(studio):
    """An admin releases a changed lost_card through the same ops; returns the live version."""
    from synapse.studio.ops import Actor
    body = dict(seed.seed_bodies()["lost_card"])
    body["purpose"] = "changed in the console"
    admin = Actor("adm-0101", "owner", "shell", None)
    return seed.release(studio, "lost_card", body, actor=admin), body


def test_a_rerun_leaves_an_active_version_someone_else_released(studio):
    seed.seed(studio)
    live, body = _console_release(studio)
    assert live == "v002"
    assert seed.seed(studio)["lost_card"] is None
    assert studio.store.active_version("agent", "lost_card").created_by == "adm-0101"


def test_force_replaces_an_active_version_someone_else_released(studio):
    seed.seed(studio)
    _console_release(studio)
    assert seed.seed(studio, force=True)["lost_card"] == "v003"
    assert studio.store.active_version("agent", "lost_card").created_by == "seed"


def test_a_rerun_leaves_a_draft_someone_else_is_editing_and_force_replaces_it(studio):
    seed.seed(studio)
    body = {**seed.seed_bodies()["lost_card"], "purpose": "alice is mid-edit"}
    old = studio.store.get_draft("agent", "lost_card")
    d = studio.store.put_draft("agent", "lost_card", body, expected_rev=old.rev, actor="adm-0101")
    changed = {**seed.seed_bodies()["lost_card"], "purpose": "the seed file moved on"}
    assert seed.release(studio, "lost_card", changed) is None
    assert studio.store.get_draft("agent", "lost_card").rev == d.rev and studio.store.get_draft("agent", "lost_card").body == body
    assert seed.release(studio, "lost_card", changed, force=True) == "v002"
