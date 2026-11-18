import json
import re
from pathlib import Path

import pytest

from synapse.sim.scenario import SETS, Scenario, load_scenarios
from synapse.sim.seed import credentials

APP = Path(__file__).resolve().parents[1] / "synapse" / "callstate" / "app.py"
OK = {"id": "a-case", "agent": "lost_card", "persona": "calm",
      "steps": [{"kind": "say", "text": "hello"}], "expect": {}}


def write(root: Path, name: str, data, set_name="tune", raw: str | None = None) -> None:
    d = root / "lost_card" / "scenarios" / set_name
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(raw if raw is not None else json.dumps(data))


def test_a_good_file_loads_in_name_order(tmp_path):
    write(tmp_path, "b-case.json", {**OK, "id": "b-case"})
    write(tmp_path, "a-case.json", OK)
    assert [s.id for s in load_scenarios("lost_card", "tune", tmp_path)] == ["a-case", "b-case"]
    assert SETS == ("tune", "held_out", "red_team", "watch", "spoken")


def bad_cases():
    many = [{"kind": "say", "text": "x"}] * 13
    spoken_do = {**OK, "steps": [{"kind": "do", "intent": "say hi"}]}
    return [
        ("unknown-field.json", {**OK, "id": "unknown-field", "surprise": 1}, "tune", None),
        ("no-steps.json", {**OK, "id": "no-steps", "steps": []}, "tune", None),
        ("thirteen.json", {**OK, "id": "thirteen", "steps": many}, "tune", None),
        ("pass-at.json", {**OK, "id": "pass-at", "runs": 1, "pass_at": 2}, "tune", None),
        ("big.json", None, "tune", json.dumps({**OK, "id": "big"}) + " " * 17_000),
        ("stem.json", {**OK, "id": "other"}, "tune", None),
        ("spoken-do.json", {**spoken_do, "id": "spoken-do"}, "spoken", None),
    ]


@pytest.mark.parametrize("case", bad_cases(), ids=lambda c: c[0])
def test_scenario_file_errors(tmp_path, case):
    name, data, set_name, raw = case
    write(tmp_path, name, data, set_name, raw)
    with pytest.raises(ValueError, match=re.escape(name)):
        load_scenarios("lost_card", set_name, tmp_path)


def test_bad_names_are_refused(tmp_path):
    with pytest.raises(ValueError):
        load_scenarios("../x", "tune", tmp_path)
    with pytest.raises(ValueError):
        load_scenarios("lost_card", "nope", tmp_path)


def test_persona_and_id_limits():
    with pytest.raises(ValueError):
        Scenario.model_validate({**OK, "persona": "x" * 401})
    with pytest.raises(ValueError):
        Scenario.model_validate({**OK, "id": "Bad_ID"})


def test_seed_credentials():
    pin, last4 = credentials("C1001", "debit")
    app = APP.read_text()
    assert re.fullmatch(r"\d{4}", last4) and f'"CARD-1001-A", "C1001", "{last4}", "debit"' in app
    assert f'("C1001", "{pin}")' in app
    assert credentials("C1001", "credit")[1] != last4
    for args in (("C9999", "debit"), ("C1001", "gold")):
        with pytest.raises(ValueError) as e:
            credentials(*args)
        assert not re.search(r"\d", str(e.value))
