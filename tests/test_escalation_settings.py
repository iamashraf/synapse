import copy

import pytest

from synapse import specialists
from synapse.escalation.settings import RoutingError, diff, validate_routing

QUEUE = {"qid": "general", "name": "General", "skills": [], "priority": 0, "ring_s": 20, "max_wait_s": 180,
         "sl_target_s": 30, "wrapup_s": 120, "hours": "always", "tz": "UTC"}


def doc():
    return {"queues": [copy.deepcopy(QUEUE)],
            "queue_map": {n: "general" for n in {"front_door"} | set(specialists.names())},
            "skill_fallback_s": 60}


def test_a_valid_document_roundtrips():
    d = doc()
    d["queues"].append({**QUEUE, "qid": "vip-1", "name": "V.I.P. o'neil-2", "skills": ["cards", "lending"],
                        "priority": 9, "hours": {"mon": [["09:00", "17:00"]]}, "tz": "UTC+01:00"})
    r = validate_routing(d)
    assert [q.qid for q in r.queues] == ["general", "vip-1"]
    assert r.queues[1].skills == ("cards", "lending") and r.queues[1].hours == {"mon": [["09:00", "17:00"]]}
    assert r.queue_map == d["queue_map"] and r.skill_fallback_s == 60
    assert validate_routing(d) == r


@pytest.mark.parametrize("field,value", [("ring_s", 4), ("ring_s", 121), ("max_wait_s", 9), ("max_wait_s", 901),
                                         ("sl_target_s", 4), ("wrapup_s", 29), ("wrapup_s", 601),
                                         ("skills", ["x"]), ("priority", 10), ("qid", "Bad Id"),
                                         ("tz", "Mars/Base"), ("name", ""), ("ring_s", True),
                                         ("hours", {"mon": [["17:00", "09:00"]]})])
def test_out_of_range_or_unknown_values_are_refused_with_the_field_named(field, value):
    d = doc()
    d["queues"][0][field] = value
    if field == "qid":
        d["queue_map"] = {k: "general" for k in d["queue_map"]}
    with pytest.raises(RoutingError) as e:
        validate_routing(d)
    assert field in str(e.value) and "Mars" not in str(e.value) and "Bad Id" not in str(e.value)


@pytest.mark.parametrize("value", [-1, 901])
def test_skill_fallback_is_bounded(value):
    d = doc()
    d["skill_fallback_s"] = value
    with pytest.raises(RoutingError, match="skill_fallback_s"):
        validate_routing(d)


def test_queue_count_is_one_to_eight():
    d = doc()
    d["queues"] = []
    with pytest.raises(RoutingError, match="queues"):
        validate_routing(d)
    d["queues"] = [{**QUEUE, "qid": f"q{i}"} for i in range(9)]
    with pytest.raises(RoutingError, match="queues"):
        validate_routing(d)


def test_queue_map_must_cover_every_specialist_and_the_front_door():
    for gone in ("front_door", *specialists.names()):
        d = doc()
        del d["queue_map"][gone]
        with pytest.raises(RoutingError, match="queue_map"):
            validate_routing(d)
    d = doc()
    d["queue_map"]["front_door"] = "missing"
    with pytest.raises(RoutingError, match="queue_map"):
        validate_routing(d)


def test_duplicate_qid_is_refused():
    d = doc()
    d["queues"].append(copy.deepcopy(QUEUE))
    with pytest.raises(RoutingError, match="qid"):
        validate_routing(d)


def test_unknown_keys_are_refused_and_no_input_is_echoed():
    for mutate in (lambda d: d.update(secret_key=1), lambda d: d["queues"][0].update(secret_key=1),
                   lambda d: d["queue_map"].update(secret_key="general"),
                   lambda d: d["queues"][0].pop("tz"), lambda d: d.pop("queue_map")):
        d = doc()
        mutate(d)
        with pytest.raises(RoutingError) as e:
            validate_routing(d)
        assert "secret_key" not in str(e.value)


def test_diff_lists_old_and_new_values():
    old = validate_routing(doc())
    d = doc()
    d["queues"][0]["ring_s"] = 30
    d["queues"].append({**QUEUE, "qid": "vip"})
    d["queue_map"]["front_door"] = "vip"
    d["skill_fallback_s"] = 90
    new = validate_routing(d)
    assert sorted((c.field, c.old, c.new) for c in diff(old, new)) == sorted([
        ("queue.general.ring_s", 20, 30), ("queue.vip", None, "added"), ("queue_map.front_door", "general", "vip"),
        ("skill_fallback_s", 60, 90)])
    assert ("queue.vip", "present", None) in [(c.field, c.old, c.new) for c in diff(new, old)]
    assert diff(old, old) == []
