"""Which provider served an answer, by which route and why: on the /search reply, in the answer record, and on the console's answer detail. Old records have none."""
import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from test_answerlog import CALL, rec

from synapse.knowledge.answer_routes import answer_view
from synapse.knowledge.answerlog import AnswerLog, AnswerRecord

SERVED = {"provider": "citemind", "route": "guides", "route_why": "fallback:http_503"}


def test_a_record_keeps_the_three_fields_and_the_detail_view_shows_them(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec(**SERVED))
    row = log.get("a" * 32)
    assert {k: row[k] for k in SERVED} == SERVED
    assert {k: answer_view(row, full=True)[k] for k in SERVED} == SERVED
    assert not set(SERVED) & set(answer_view(row, full=False))   # the list is unchanged


def test_a_record_from_before_they_were_kept_loads_and_shows_none(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    old = json.loads(rec().model_dump_json())
    for k in SERVED:
        del old[k]   # the stored body of an old row has no such keys
    assert AnswerRecord(**old).provider == ""
    with log._db() as db:
        db.execute("INSERT INTO answers (answer_id, call_id, created_at, body) VALUES (?, ?, ?, ?)", ("b" * 32, CALL, old["created_at"], json.dumps(old)))
    row = log.get("b" * 32)
    assert all(answer_view(row, full=True)[k] is None for k in SERVED)


@pytest.mark.parametrize("field, value", [("provider", "a b"), ("route", "x" * 61), ("route_why", "fees; drop"), ("provider", "ünï")])
def test_a_value_that_is_not_a_name_is_refused(field, value):
    with pytest.raises(ValidationError):
        rec(**{field: value})


def test_the_post_route_takes_the_fields_and_an_unknown_key_is_still_refused(tmp_path):
    from fastapi.testclient import TestClient
    from test_ground_service import FakeCallState

    from synapse.redteam.ground_fakes import knowledge_app
    app = knowledge_app(tmp_path, callstate=FakeCallState(), answer_log=AnswerLog(tmp_path / "a.db"))
    c = TestClient(app)
    body = json.loads(rec(**SERVED).model_dump_json()) | {"call_id": "u"}
    assert c.post("/answers", json=body, headers={"Authorization": "Bearer tok-u"}).status_code == 200
    assert c.post("/answers", json=body | {"cache_key": "x"}, headers={"Authorization": "Bearer tok-u"}).status_code == 422


def test_the_worker_records_what_the_search_said_and_leaves_a_bad_value_out(tmp_path):
    from fake_llm import say as llm_say
    from test_knowledge_agents import SWIFT, Q, kharness
    from test_knowledge_no_answer import Scripted, record
    served = {"provider": "citetrail", "route": "general", "route_why": "default"}
    h = kharness(tmp_path, knowledge={Q: SWIFT | served | {"route_why": "not a name!"}}, llm=Scripted(["ok"], [llm_say(Q, "A SWIFT payment costs fifteen pounds.")]))
    h.run(Q)
    r = record(h)
    assert (r["provider"], r["route"], "route_why" in r) == ("citetrail", "general", False)
    AnswerRecord(**{**r, "created_at": datetime.now(UTC).isoformat()})   # the record the service would take


def _recording():
    from synapse.workers.knowledge_record import Recording
    r = Recording()
    r._init_record()
    return r


SERVED = {"provider": "citetrail", "route": "general", "route_why": "default"}


def test_an_old_knowledge_service_that_sends_only_the_route_leaves_the_three_fields_out_so_the_record_is_not_refused():
    r = _recording()
    r._observe({"route": "-"})   # the reply of the knowledge service before provider modes: the route, no provider
    assert r._served == {}


def test_a_reply_that_names_its_provider_keeps_all_three():
    r = _recording()
    r._observe(SERVED)
    assert r._served == SERVED


def test_a_later_search_of_the_reply_replaces_the_fields_and_never_mixes_two_searches():
    r = _recording()
    r._observe(SERVED)
    r._observe({"provider": "citemind", "route": "guides"})   # no route_why: the first search's must not survive
    assert r._served == {"provider": "citemind", "route": "guides"}
    r._observe({"route": "-"})
    assert r._served == {}
