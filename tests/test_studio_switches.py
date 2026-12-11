"""The studio's red team switches: every one is off unless set to 1."""
from synapse.studio.models import current_models, switches


def test_every_red_team_switch_is_off_by_default():
    got = switches({})
    assert got == {"agent_eval": False, "red_team_required": False, "models_differ": None, "models": None, "auto_rerun": False}


def test_each_switch_turns_on_its_own_part():
    assert switches({"STUDIO_RED_TEAM_REQUIRED": "1"})["red_team_required"] is True
    j = switches({"STUDIO_JUDGE_DIFFERS": "1"})
    assert callable(j["models_differ"]) and callable(j["models"]) and j["auto_rerun"] is False
    r = switches({"STUDIO_RED_TEAM_RERUN": "1"})
    assert r["auto_rerun"] is True and callable(r["models"]) and r["models_differ"] is None
    assert switches({"STUDIO_RED_TEAM_REQUIRED": "true", "STUDIO_JUDGE_DIFFERS": "0"})["red_team_required"] is False


def test_the_role_models_come_from_the_providers_file():
    m = current_models("lost_card", {})
    assert set(m) == {"agent_model", "judge_model"} and all(isinstance(v, str) and v for v in m.values())


def test_a_providers_file_that_cannot_be_read_fails_the_check_and_stops_nothing(tmp_path):
    env = {"STUDIO_JUDGE_DIFFERS": "1", "SYNAPSE_PROVIDERS_FILE": str(tmp_path / "missing.toml")}
    s = switches(env)
    assert s["models_differ"]() is False and s["models"]("lost_card") is None
