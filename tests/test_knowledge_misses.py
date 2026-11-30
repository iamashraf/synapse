"""Knowledge misses: a closed-list reason derived on read from the answer log (nothing new stored but two record fields),
a 14 day window, counts by reason and tag, and GET /answers/misses for the console identity only."""
from datetime import UTC, datetime, timedelta

import pytest

from synapse.knowledge.answerlog import AnswerLog, miss_reason
from test_answerlog import rec
from test_knowledge_answers_read import TOKEN, built


def aid(n: int) -> str:
    return f"{n:032x}"


def test_the_closed_list_of_reasons():
    row = lambda **k: {"status": "cited", "failures": [], "checks": {}, "low_confidence": False, "review": None, **k}  # noqa: E731
    assert miss_reason(row()) is None
    assert miss_reason(row(status="refused_in_code")) == ("not_in_corpus", None)
    assert miss_reason(row(status="replaced", failures=["figures"])) == ("failed_check", "figures")
    assert miss_reason(row(status="replaced", failures=["source"])) == ("failed_check", "uncited")
    assert miss_reason(row(status="replaced", failures=["whatever"], checks={"currency": "fail"})) == ("failed_check", "currency")
    assert miss_reason(row(status="replaced")) == ("failed_check", "other")
    assert miss_reason(row(status="partial")) == ("partial", None)
    assert miss_reason(row(low_confidence=True)) == ("low_grounding", None)
    assert miss_reason(row(review={"verdict": "incorrect"})) == ("reviewed_incorrect", None)
    assert miss_reason(row(review={"verdict": "correct"})) is None
    for quiet in ("unavailable", "ack"):   # a service that is down, or an acknowledgement, is not a knowledge miss
        assert miss_reason(row(status=quiet, review={"verdict": "incorrect"})) is None


def test_record_fields_default_and_are_stored(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec(aid(1)))
    log.add(rec(aid(2), low_confidence=True, searched_tags=["fees", "cards"]))
    a, b = log.get(aid(1)), log.get(aid(2))
    assert (a.get("low_confidence", False), a.get("searched_tags", [])) == (False, [])
    assert (b["low_confidence"], b["searched_tags"]) == (True, ["fees", "cards"])


def test_misses_count_by_reason_and_tag_inside_the_window(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    now = datetime.now(UTC)
    log.add(rec(aid(1), status="refused_in_code", passages=[], cited=[], searched_tags=["fees"], question="What is the Swift fee"))
    log.add(rec(aid(2), status="refused_in_code", passages=[], cited=[], searched_tags=["fees"], question="what is the swift fee"))
    log.add(rec(aid(3), status="replaced", failures=["figures"], tags=["cards"], question="what is the card limit"))
    log.add(rec(aid(4), status="cited"))   # a clean answer
    log.add(rec(aid(5), status="refused_in_code", passages=[], cited=[], created_at=(now - timedelta(days=15)).isoformat()))   # outside 14 days
    log.add(rec(aid(6), status="cited", tags=["cards"]))
    log.review(aid(6), "incorrect", "sam")
    out = log.misses(14)
    assert out["days"] == 14 and out["total"] == 4
    assert out["by_reason"] == {"not_in_corpus": 2, "failed_check": 1, "reviewed_incorrect": 1}
    assert out["by_tag"] == {"fees": 2, "cards": 2}
    top = {r["answer_id"]: r for r in out["rows"]}
    assert top[aid(1)]["repeats"] == 2 and top[aid(2)]["repeats"] == 2 and top[aid(3)]["repeats"] == 1   # exact match on the lowercased question
    assert top[aid(3)]["sub"] == "figures" and top[aid(1)]["tags"] == ["fees"]
    assert out["rows"][0]["created_at"] >= out["rows"][-1]["created_at"]   # newest first


def test_agent_and_reason_filters(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec(aid(1), agent="a_one", status="partial"))
    log.add(rec(aid(2), agent="b_two", status="partial"))
    log.add(rec(aid(3), agent="b_two", status="refused_in_code", passages=[], cited=[]))
    assert log.misses(14, agent="b_two")["total"] == 2
    out = log.misses(14, agent="b_two", reason="partial")
    assert out["total"] == 1 and out["by_reason"] == {"partial": 1, "not_in_corpus": 1} and [r["answer_id"] for r in out["rows"]] == [aid(2)]


@pytest.fixture
def env(tmp_path):
    return built(tmp_path, TOKEN)


def test_route_is_console_only_needs_the_bearer_and_is_not_an_answer_id(env):
    env.log.add(rec(aid(1), status="partial", question="my card 4929 1234 5678 9012 fees"))
    r = env("/answers/misses")
    assert r.status_code == 200 and r.json()["total"] == 1 and r.json()["days"] == 14 and "9012" not in r.text
    assert env("/answers/misses", bearer=None).status_code == 403
    assert env("/answers/misses", peer="agent").status_code == 403
    assert env("/answers/misses?reason=nope").status_code == 422
    assert env("/answers/misses?agent=Bad%20Name").status_code == 422
