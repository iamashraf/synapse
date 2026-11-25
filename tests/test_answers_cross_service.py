"""A real AnswerLog row (created and reviewed) through the real knowledge app and the real console: its times show, nothing is logged as unsafe."""
import logging
import sqlite3
from datetime import UTC, datetime

import httpx
import pytest
from knowledge_fakes import FakeEmbedder, count_words, write

from console_fixtures import Env
from synapse.console.answers_api import AnswersConfig
from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from test_answerlog import rec

READ, WRITE = "r" * 48, "w" * 48
Z = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"


class FakeCallState:
    def get_state(self, *a, **k):
        raise AssertionError("no call-state here")


@pytest.fixture
def setup(tmp_path):
    write(tmp_path, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs £15.")
    index = Index.build(load_corpus(tmp_path, count_words, max_tokens=1000), FakeEmbedder())
    log = AnswerLog(tmp_path / "answers.db")
    ka = create_app(index=index, callstate=FakeCallState(), answer_log=log, read_token=READ, write_token=WRITE)

    def client(token):
        return httpx.AsyncClient(base_url="http://k", transport=httpx.ASGITransport(app=ka), headers={"Authorization": f"Bearer {token}"})
    env = Env(tmp_path, answers=AnswersConfig(client(READ), client(WRITE)))
    return env, log, tmp_path


def test_times_survive_the_trip(setup, caplog):
    env, log, tmp = setup
    log.add(rec("a" * 32))
    log.add(rec("b" * 32))
    with sqlite3.connect(tmp / "answers.db") as db:   # b is a row an older release wrote
        db.execute("UPDATE answers SET created_at = '2026-11-01T10:00:00+00:00', body = json_set(body, '$.created_at', '2026-11-01T10:00:00+00:00') WHERE answer_id = ?", ("b" * 32,))
        db.execute("INSERT INTO reviews (answer_id, verdict, reviewer, note, reviewed_at) VALUES (?, 'correct', 'old', '', '2026-11-02T10:00:00+00:00')", ("b" * 32,))
    c = env.sup
    caplog.set_level(logging.WARNING)
    r = c.post("/api/answers/" + "a" * 32 + "/review", json={"verdict": "correct", "note": ""}, headers=c.h)
    out = r.json()
    assert out["review"]["reviewed_at"] and out["review"]["reviewed_at"].endswith("Z")
    rows = {r["answer_id"]: r for r in c.get("/api/answers").json()["answers"]}
    assert all(r["created_at"] for r in rows.values())
    assert rows["a" * 32]["review"]["reviewed_at"] and rows["b" * 32]["review"]["reviewed_at"] == "2026-11-02T10:00:00Z"
    assert rows["b" * 32]["created_at"] == "2026-11-01T10:00:00Z"
    d = c.get("/api/answers/" + "a" * 32).json()
    assert d["created_at"] and d["review"]["reviewed_at"]
    assert "unsafe_field" not in caplog.text
