"""POST /answers/{id}/review on the knowledge service: the write bearer only, the console identity only, latest wins, the note masked and never returned."""
import asyncio
import json
import sqlite3

import httpx
import pytest
from knowledge_fakes import FakeEmbedder, count_words, write

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from synapse.policy.routes import KNOWLEDGE_ROUTES
from synapse.tls.asgi import PolicyMiddleware
from synapse.tls.policies import KNOWLEDGE
from test_answerlog import rec
from test_knowledge_answers_read import FakeCallState, Peer

READ = "r" * 48
WRITE = "w" * 48
ID = "a" * 32
PATH = f"/answers/{ID}/review"
CARD = "4111 1111 1111 1111"


def built(tmp_path, write_token=WRITE, mtls=True):
    write(tmp_path, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs £15.")
    index = Index.build(load_corpus(tmp_path, count_words, max_tokens=1000), FakeEmbedder())
    log = AnswerLog(tmp_path / "answers.db")
    log.add(rec(ID))
    app = create_app(index=index, callstate=FakeCallState(), answer_log=log, read_token=READ, write_token=write_token)
    guarded = PolicyMiddleware(app, KNOWLEDGE) if mtls else app   # plain mode: the compose base stack, no peer identity

    def call(method, path, bearer=WRITE, peer="console", body=None, content=None):
        headers = {"Authorization": f"Bearer {bearer}"} if bearer is not None else {}
        kw = {"json": body} if content is None else {"content": content, "headers": {**headers, "Content-Type": "application/json"}}
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=Peer(guarded, peer)), base_url="http://k") as c:
                return await c.request(method, path, **({"headers": headers} | kw))
        return asyncio.run(go())
    call.log, call.db = log, tmp_path / "answers.db"
    return call


@pytest.fixture
def env(tmp_path):
    return built(tmp_path)


def review(env, verdict="correct", note="", **kw):
    return env("POST", PATH, body={"verdict": verdict, "reviewer": "sup.ana", "note": note}, **kw)


# ---- the gate first ----------------------------------------------------------------------------------------------

def test_review_without_bearer_403(env):
    r = review(env, bearer=None)
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}
    assert env.log.get(ID)["review"] is None


def test_review_with_the_read_bearer_403(env):
    r = review(env, bearer=READ)
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}
    assert env.log.get(ID)["review"] is None


@pytest.mark.parametrize("tok", [None, "", "short"])
def test_review_without_a_write_token_configured_503(tmp_path, tok):
    e = built(tmp_path, write_token=tok)
    r = review(e)
    assert r.status_code == 503 and r.json() == {"detail": "not configured"}
    assert e.log.get(ID)["review"] is None


@pytest.mark.parametrize("bearer", [None, "", READ, WRITE + "x", "z" * 5000])
@pytest.mark.parametrize("path,body", [(PATH, {"verdict": "correct", "reviewer": "sup.ana"}), ("/answers/" + "b" * 32 + "/review", {"verdict": "correct", "reviewer": "sup.ana"}),
                                       (PATH, {"verdict": "maybe"}), ("/answers/x/review", {})])
def test_plain_mode_the_bearer_alone_holds_and_answers_first(tmp_path, bearer, path, body):
    e = built(tmp_path, mtls=False)
    r = e("POST", path, bearer=bearer, body=body)
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}   # before any 404 or 422
    assert e.log.get(ID)["review"] is None
    assert review(e).status_code == 200


@pytest.mark.parametrize("peer", ["agent", "callstate", "memory", "studio", "knowledge", "retention", "observer", "browser", "e2e", None])
def test_review_only_from_the_console_identity(env, peer):
    r = review(env, peer=peer)
    assert r.status_code == 403 and r.json() == {"detail": "identity not allowed"}


def test_read_bearer_still_reads(env):
    assert env("GET", "/answers", bearer=READ).status_code == 200
    assert env("GET", f"/answers/{ID}", bearer=READ).status_code == 200
    assert env("GET", "/answers", bearer=WRITE).status_code == 403   # and the write bearer does not read


# ---- the write ---------------------------------------------------------------------------------------------------

def test_review_stores_and_latest_wins(env):
    first = review(env, "correct")
    assert first.status_code == 200
    assert first.json() == {"answer_id": ID, "review": {"verdict": "correct", "reviewed_at": first.json()["review"]["reviewed_at"]}}
    second = review(env, "incorrect")
    assert second.status_code == 200 and second.json()["review"]["verdict"] == "incorrect"
    got = env("GET", f"/answers/{ID}", bearer=READ).json()
    assert got["review"] == {"verdict": "incorrect", "reviewed_at": second.json()["review"]["reviewed_at"]}


def test_review_note_masked_and_never_returned(env):
    r = review(env, note=f"customer read out card {CARD}")
    assert r.status_code == 200 and CARD not in r.text and "customer read out" not in r.text
    for path in ("/answers", f"/answers/{ID}"):
        body = env("GET", path, bearer=READ).text
        assert CARD not in body and "customer read out" not in body and "sup.ana" not in body
    with sqlite3.connect(env.db) as db:
        (note,) = db.execute("SELECT note FROM reviews WHERE answer_id = ?", (ID,)).fetchone()
    assert note == "customer read out card [number withheld]"


@pytest.mark.parametrize("answer_id", ["b" * 32, "not-an-id", "A" * 32])
def test_review_unknown_id_404(env, answer_id):
    r = env("POST", f"/answers/{answer_id}/review", body={"verdict": "correct", "reviewer": "sup.ana", "note": ""})
    assert r.status_code == 404 and r.json() == {"detail": "not found"}


@pytest.mark.parametrize("body", [{"verdict": "maybe", "reviewer": "sup.ana"}, {"reviewer": "sup.ana"}, {"verdict": "correct", "reviewer": "Bad Name"},
                                  {"verdict": "correct", "reviewer": "sup.ana", "note": "x" * 501}])
def test_review_bad_verdict_422(env, body):
    r = env("POST", PATH, body=body)
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"}
    assert env.log.get(ID)["review"] is None


def escaped(note):
    return json.dumps({"verdict": "correct", "reviewer": "sup.ana", "note": note})   # ensure_ascii: 12 bytes per emoji


def test_the_longest_note_fits_the_body_cap_even_json_escaped(env):
    assert len(escaped("\U0001F600" * 500)) > 4096
    assert env("POST", PATH, content=escaped("\U0001F600" * 500)).status_code == 200
    r = env("POST", PATH, content=escaped("\U0001F600" * 501))
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"}
    assert env("POST", PATH, content=escaped("x" * 9000)).status_code == 413


def test_review_extra_field_422(env):
    r = env("POST", PATH, body={"verdict": "correct", "reviewer": "sup.ana", "note": "", "reviewed_at": "2020-01-01"})
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"}


def test_review_store_failure_is_a_uniform_503(env, monkeypatch):
    monkeypatch.setattr(env.log, "review", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("disk")))
    r = review(env)
    assert r.status_code == 503 and r.json() == {"detail": "answer log unavailable"}


def test_review_log_line_has_no_note_or_reviewer(env, caplog):
    caplog.set_level("INFO", logger="synapse.knowledge")
    review(env, "incorrect", note=f"card {CARD}")
    text = caplog.text
    assert f"answer review answer_id={ID} verdict=incorrect" in text and text.count(f"answer_id={ID} verdict=") == 1   # one line per review
    assert "sup.ana" not in text and CARD not in text and "withheld" not in text


# ---- policy rows -------------------------------------------------------------------------------------------------

def test_the_policy_rows():
    assert KNOWLEDGE["POST /answers/{answer_id}/review"] == frozenset({"console"})
    spec = KNOWLEDGE_ROUTES["POST /answers/{answer_id}/review"]
    assert spec.action == "knowledge.answers_review" and spec.static
