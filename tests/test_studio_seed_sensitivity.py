"""The caller-data policy is released through the studio's own ops: v001 the default, v002 with the order number."""
import pytest
from test_studio_seed import audited, studio  # noqa: F401  (the fixture)

from synapse.studio import bundle, seed


def test_the_policy_is_released_as_v001_then_v002_through_the_ops(studio):
    assert seed.seed_sensitivity(studio) == ["v001", "v002"]
    v = studio.store.active_version("sensitivity", "sensitivity")
    assert v.version == "v002" and v.created_by == "seed"
    assert [c.id for c in bundle.store_activeset(studio.store).sensitivity[1].classes] == ["order_ref"]
    mine = [a for a, ref in audited(studio) if ref and ref.split("@")[0] == "block:sensitivity"]
    assert [x for x in mine if x in ("studio.submit", "studio.gate", "studio.promote_test", "studio.activate")] == ["studio.submit", "studio.gate", "studio.promote_test", "studio.activate"] * 2


def test_a_second_run_changes_nothing_and_never_goes_back_to_v001(studio):
    seed.seed_sensitivity(studio)
    before = audited(studio)
    assert seed.seed_sensitivity(studio) == [None, None]
    assert audited(studio) == before
    assert studio.store.active_version("sensitivity", "sensitivity").version == "v002"


def test_a_missing_folder_is_an_error(tmp_path, studio):
    with pytest.raises(FileNotFoundError):
        seed.seed_sensitivity(studio, root=tmp_path)
