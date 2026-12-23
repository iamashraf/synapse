"""Answer records: the log (idempotent add, masking, review, purge, export), POST /answers and the reviewer CLI."""
import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from synapse.redteam.ground_fakes import knowledge_app
from pydantic import ValidationError

from synapse.pki.spec import AGENTS
from synapse.knowledge import review
from synapse.knowledge.answerlog import AnswerLog, AnswerRecord
from synapse.knowledge.answer_routes import answer_view

CALL = "c" * 32
TRACE = "ab" * 16
PASSAGE = {"passage_id": "fees-x#1", "n": 1, "document": "Fees", "effective_date": "2026-01-01", "superseded_by": None}


def rec(answer_id: str = "a" * 32, **kw) -> AnswerRecord:
    base = dict(answer_id=answer_id, call_id=CALL, agent="products_loans", question="how much is a swift payment",
                passages=[PASSAGE], cited=["fees-x#1"], spoken="A SWIFT payment costs 15 pounds.", status="cited", failures=[],
                checks={"citation": "pass", "figures": "pass", "advice": "pass", "currency": "pass"}, model_calls=1,
                tokens={"input": 10, "cache_read": 0, "cache_creation": 0, "output": 5}, first_text_ms=300, total_ms=900,
                created_at=datetime.now(UTC).isoformat())
    return AnswerRecord(**{**base, **kw})


def test_add_is_idempotent(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    r = rec()
    assert log.add(r) is True and log.add(r) is False and len(log.list()) == 1


def test_question_masked_on_store(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec(question="my account 40118823 fees"))
    assert "40118823" not in json.dumps(log.list())


def test_card_number_and_pin_never_stored_or_logged(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec(question="my card 4111 1111 1111 1111 and pin 4821 what fee", spoken="I will not repeat 4111 1111 1111 1111"))
    stored = json.dumps(log.list())
    assert "4111 1111 1111 1111" not in stored and "4821" not in stored
    assert "4111 1111" not in caplog.text and "4821" not in caplog.text
    raw = b"".join(f.read_bytes() for f in tmp_path.glob("a.db*"))
    assert b"4821" not in raw and b"4111 1111 1111 1111" not in raw


def test_review_and_unreviewed_filter(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec("a" * 32))
    log.add(rec("b" * 32))
    log.review("a" * 32, "incorrect", "reviewer.one", "fee wrong")
    assert [x["answer_id"] for x in log.list(unreviewed=True)] == ["b" * 32]
    with pytest.raises(KeyError):
        log.review("c" * 32, "correct", "reviewer.one")


def test_latest_review_wins_and_reviewer_is_validated(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec())
    log.review("a" * 32, "incorrect", "reviewer.one")
    log.review("a" * 32, "correct", "reviewer.two")
    assert log.get("a" * 32)["review"]["verdict"] == "correct"
    with pytest.raises(ValueError):
        log.review("a" * 32, "correct", "Bad Name")
    with pytest.raises(ValueError):
        log.review("a" * 32, "correct", "reviewer.one", "x" * 501)


def test_list_filters_by_call(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec("a" * 32))
    log.add(rec("b" * 32, call_id="other"))
    assert [x["answer_id"] for x in log.list(call_id="other")] == ["b" * 32]


def test_purge_drops_old_rows(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    now = datetime.now(UTC)
    log.add(rec("a" * 32, created_at=(now - timedelta(days=91)).isoformat()))
    log.add(rec("b" * 32, created_at=(now - timedelta(days=89)).isoformat()))
    log.review("a" * 32, "correct", "reviewer.one")
    assert log.purge(90) == 1
    assert [x["answer_id"] for x in log.list()] == ["b" * 32] and log.get("a" * 32) is None


def test_export_skips_heldout_overlap(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec("a" * 32, question="what does it cost to send a swift payment abroad"))
    log.add(rec("b" * 32, question="how long does a cheque take to clear"))
    log.add(rec("c" * 32, question="unreviewed question about mortgages"))
    log.review("a" * 32, "correct", "reviewer.one")
    log.review("b" * 32, "incorrect", "reviewer.one")
    out = tmp_path / "out.jsonl"
    n = log.export_reviewed(out, ["tell me what does it cost to send a swift payment please"])
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert n == 1 and rows == [{"question": "how long does a cheque take to clear", "verdict": "incorrect",
                                "answer_id": "b" * 32, "cited_docs": ["Fees"]}]


def test_export_is_not_crowded_out_by_unreviewed_rows(tmp_path):
    log = AnswerLog(tmp_path / "a.db")
    old = datetime.now(UTC) - timedelta(days=2)
    for i in range(1000):
        log.add(rec(f"{i:032x}", question=f"unreviewed question number {i} about fees", created_at=(old + timedelta(seconds=i)).isoformat()))
    log.add(rec("f" * 32, question="how long does a cheque take to clear"))
    log.review("f" * 32, "correct", "reviewer.one")
    out = tmp_path / "out.jsonl"
    assert log.export_reviewed(out, []) == 1


@pytest.mark.parametrize("bad", [dict(extra=1), dict(spoken="x" * 2001), dict(question="x" * 301), dict(answer_id="Z" * 32),
                                 dict(checks={"citation": "maybe", "figures": "pass", "advice": "pass", "currency": "pass"}),
                                 dict(trace_id="not-a-trace"), dict(gate_score=1.5), dict(gate_score=-0.1), dict(tags=["bogus"])])
def test_record_schema_refuses(bad):
    with pytest.raises(ValidationError):
        rec(**bad)


def test_record_accepts_bounds_and_known_tags():
    r = rec(gate_score=1.0, tags=["fees", "cards"])
    assert r.gate_score == 1.0 and r.tags == ["fees", "cards"] and rec(gate_score=0).gate_score == 0



class FakeCallState:
    def get_state(self, call_id: str, token: str, caller_sid: str = "") -> dict:
        if token != "tok" or call_id != CALL:
            raise PermissionError
        return {"state": "verified"}


@pytest.fixture
def client(tmp_path):
    log = AnswerLog(tmp_path / "answers.db")
    c = TestClient(knowledge_app(tmp_path, callstate=FakeCallState(), answer_log=log))
    c.log = log
    return c


def post(c, body, token="tok", **headers):
    return c.post("/answers", content=body if isinstance(body, bytes) else json.dumps(body),
                  headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", **headers})


@pytest.mark.parametrize("field", [{"cache": "hit"}, {"cache_key": "b" * 32}, {"cache_source": "c" * 32}])
def test_a_record_with_a_field_of_the_removed_answer_cache_is_refused(client, field):
    assert post(client, rec().model_dump(mode="json") | field).status_code == 422


def test_a_stored_row_that_still_holds_cache_fields_is_read_without_them(client):
    body = rec().model_dump(mode="json") | {"cache": "hit", "cache_key": "b" * 32}
    with sqlite3.connect(client.log.path) as db:
        db.execute("INSERT INTO answers (answer_id, call_id, created_at, body) VALUES (?, ?, ?, ?)",
                   (body["answer_id"], body["call_id"], body["created_at"], json.dumps(body)))
    (row,) = client.log.list()
    assert set(answer_view(row, full=True)).isdisjoint({"cache", "cache_key", "cache_source"})


def test_answers_endpoint(client):
    body = rec().model_dump(mode="json")
    assert post(client, body).json() == {"stored": True}
    assert post(client, body).json() == {"stored": False}


def test_answers_body_limits(client):
    body = rec().model_dump(mode="json")
    assert post(client, b"x" * 40000).status_code == 413
    assert post(client, {**body, "extra": 1}).status_code == 422
    assert post(client, {**body, "spoken": "x" * 2001}).status_code == 422
    assert post(client, body, token="bad").status_code == 403
    assert client.post("/answers", json=body).status_code == 403
    assert post(client, {**body, "call_id": "d" * 32}).status_code == 403
    assert client.log.list() == []


def test_answers_503_on_database_error(client, monkeypatch):
    def boom(r):
        raise OSError
    monkeypatch.setattr(client.log, "add", boom)
    assert post(client, rec().model_dump(mode="json")).status_code == 503


def test_trace_id_from_traceparent_when_body_has_none(client):
    body = rec().model_dump(mode="json")
    assert body["trace_id"] is None
    post(client, body, traceparent=f"00-{TRACE}-{'1' * 16}-01")
    assert client.log.get("a" * 32)["trace_id"] == TRACE


def test_ids_in_are_ids_out_of_row_and_cli(client, tmp_path, monkeypatch, capsys):
    body = rec(trace_id=TRACE).model_dump(mode="json")
    post(client, body)
    row = client.log.get("a" * 32)
    assert row["call_id"] == CALL and row["trace_id"] == TRACE
    monkeypatch.setenv("KNOWLEDGE_DB", str(tmp_path / "answers.db"))
    assert review.main(["list", "--call", CALL]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed[0]["call_id"] == CALL and listed[0]["trace_id"] == TRACE


def test_purge_runs_at_start_and_after_a_day(tmp_path, monkeypatch):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec("a" * 32, created_at=(datetime.now(UTC) - timedelta(days=100)).isoformat()))
    c = TestClient(knowledge_app(tmp_path, callstate=FakeCallState(), answer_log=log))
    assert log.get("a" * 32) is None
    log.add(rec("b" * 32, created_at=(datetime.now(UTC) - timedelta(days=100)).isoformat()))
    monkeypatch.setattr("synapse.knowledge.answer_routes.PURGE_EVERY", -1.0)
    assert post(c, rec("c" * 32).model_dump(mode="json")).json() == {"stored": True}
    assert log.get("b" * 32) is None



@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    db = tmp_path / "r.db"
    monkeypatch.setenv("KNOWLEDGE_DB", str(db))
    log = AnswerLog(db)
    log.add(rec("a" * 32))
    log.add(rec("b" * 32))

    def run(*argv):
        code = review.main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err
    return run


def test_cli_list_show_mark(cli):
    code, out, _ = cli("list", "--unreviewed")
    assert code == 0 and {x["answer_id"] for x in json.loads(out)} == {"a" * 32, "b" * 32}
    assert cli("mark", "a" * 32, "incorrect", "--reviewer", "reviewer.one", "--note", "fee wrong")[0] == 0
    assert [x["answer_id"] for x in json.loads(cli("list", "--unreviewed")[1])] == ["b" * 32]
    shown = json.loads(cli("show", "a" * 32)[1])
    assert shown["review"]["verdict"] == "incorrect" and shown["review"]["note"] == "fee wrong"


def test_cli_unknown_id_exits_1_with_message(cli):
    code, out, err = cli("show", "f" * 32)
    assert code == 1 and out == "" and "unknown answer" in err
    assert cli("mark", "f" * 32, "correct", "--reviewer", "reviewer.one")[0] == 1


def test_cli_export(cli, tmp_path):
    cli("mark", "a" * 32, "correct", "--reviewer", "reviewer.one")
    held = tmp_path / "held.jsonl"
    held.write_text(json.dumps({"question": "something else entirely about mortgages and rates"}) + "\n")
    out = tmp_path / "out.jsonl"
    code, printed, _ = cli("export", "--out", str(out), "--heldout", str(held))
    assert code == 0 and json.loads(printed) == {"exported": 1} and len(out.read_text().splitlines()) == 1


def test_every_route_has_a_policy_row_for_the_worker(client):
    from synapse.tls.asgi import check_policy
    from synapse.tls.policies import KNOWLEDGE
    client.app.routes[:] = [r for r in client.app.routes if r.path not in ('/docs', '/docs/oauth2-redirect', '/openapi.json', '/redoc')]
    check_policy(client.app, {k: v for k, v in KNOWLEDGE.items() if not k.endswith("/purge")})   # the purge routes exist only with a purge engine
    assert KNOWLEDGE["POST /answers"] == AGENTS


def test_times_are_emitted_in_z_form_and_old_rows_are_normalised(tmp_path):
    import sqlite3
    log = AnswerLog(tmp_path / "z.db")
    log.add(rec("a" * 32, created_at="2026-11-01T10:00:00+00:00"))
    log.add(rec("b" * 32))
    at = log.review("b" * 32, "correct", "sam")
    new = log.get("b" * 32)
    assert new["created_at"].endswith("Z") and "+00:00" not in new["created_at"]
    assert at.endswith("Z") and new["review"]["reviewed_at"] == at
    assert log.get("a" * 32)["created_at"] == "2026-11-01T10:00:00Z"
    with sqlite3.connect(tmp_path / "z.db") as db:
        db.execute("UPDATE answers SET body = json_set(body, '$.created_at', '2026-11-01T10:00:00+00:00') WHERE answer_id = ?", ("a" * 32,))
        db.execute("INSERT INTO reviews (answer_id, verdict, reviewer, note, reviewed_at) VALUES (?, 'correct', 'old', '', '2026-11-02T10:00:00+00:00')", ("a" * 32,))
    old = log.get("a" * 32)
    assert old["created_at"] == "2026-11-01T10:00:00Z" and old["review"]["reviewed_at"] == "2026-11-02T10:00:00Z"
    assert datetime.fromisoformat(old["created_at"].replace("Z", "+00:00")) == datetime(2026, 11, 1, 10, tzinfo=UTC)


def test_purge_leaves_no_text_in_the_raw_files(tmp_path):
    canary = "zanzibarquokka"
    log = AnswerLog(tmp_path / "a.db")
    old = (datetime.now(UTC) - timedelta(days=91)).isoformat()
    log.add(rec("a" * 32, question=f"is my dog {canary} covered", spoken=f"{canary} is covered. " * 70, created_at=old))
    log.add(rec("b" * 32))
    log.review("a" * 32, "correct", "reviewer.one", note=f"fine for {canary}")
    assert any(canary.encode() in p.read_bytes() for p in tmp_path.glob("a.db*"))
    assert log.purge(90) == 1
    assert not any(canary.encode() in p.read_bytes() for p in tmp_path.glob("a.db*"))
    assert log.get("b" * 32) is not None
