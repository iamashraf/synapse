"""GET /answers and GET /answers/{id} on the knowledge service: console identity only, read-only, masked, capped, uniform errors."""
import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from knowledge_fakes import FakeEmbedder, count_words, write

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import LIST_CAP, create_app
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from synapse.tls.policies import KNOWLEDGE
from synapse.tls.asgi import PolicyMiddleware
from test_answerlog import CALL, rec

NOW = datetime.now(UTC)
TOKEN = "r" * 48


class Peer:
    """Sets the connection's peer identity, as the TLS listener does (None: no certificate)."""

    def __init__(self, app, peer):
        self.app, self.peer = app, peer

    async def __call__(self, scope, receive, send):
        scope.setdefault("state", {})["peer"] = self.peer
        await self.app(scope, receive, send)


class FakeCallState:
    def get_state(self, call_id, token, caller_sid=""):
        raise AssertionError("a read never asks call-state")


def built(tmp_path, read_token):
    write(tmp_path, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs £15.")
    index = Index.build(load_corpus(tmp_path, count_words, max_tokens=1000), FakeEmbedder())
    log = AnswerLog(tmp_path / "answers.db")
    app = create_app(index=index, callstate=FakeCallState(), answer_log=log, read_token=read_token)
    app.routes[:] = [r for r in app.routes if r.path not in ("/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc")]
    guarded = PolicyMiddleware(app, KNOWLEDGE)

    def get(path, peer="console", bearer=TOKEN, **kw):
        kw["headers"] = {**({"Authorization": f"Bearer {bearer}"} if bearer is not None and "headers" not in kw else {}), **kw.get("headers", {})}
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=Peer(guarded, peer)), base_url="http://k") as c:
                return await c.request(kw.pop("method", "GET"), path, **kw)
        return asyncio.run(go())
    get.log, get.app = log, app
    return get


@pytest.fixture
def env(tmp_path):
    return built(tmp_path, TOKEN)


def at(minutes):
    return (NOW - timedelta(minutes=minutes)).isoformat()


# ---- who may read ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("peer", ["agent", "callstate", "memory", "studio", "knowledge", "retention", "observer", "browser", "e2e", None])
@pytest.mark.parametrize("path", ["/answers", "/answers/" + "a" * 32])
def test_only_the_console_identity_reads(env, peer, path):
    env.log.add(rec())
    r = env(path, peer)
    assert r.status_code == 403 and r.json() == {"detail": "identity not allowed"}


def test_console_reads_and_the_agent_still_writes(env):
    assert env("/answers", "console").status_code == 200
    body = rec("b" * 32).model_dump(mode="json")
    r = env("/answers", "agent", method="POST", content=json.dumps(body), headers={"Authorization": "Bearer t", "Content-Type": "application/json"})
    assert r.status_code == 503   # reaches the handler: call-state is not answering, which this fake says by raising
    assert env("/answers", "console", method="POST", content=json.dumps(body)).status_code == 403
    for m in ("PUT", "PATCH", "DELETE"):
        assert env("/answers/" + "a" * 32, "console", method=m).status_code in (403, 404, 405)


def test_the_policy_table_is_the_console_only_for_both_reads():
    assert KNOWLEDGE["GET /answers"] == KNOWLEDGE["GET /answers/{answer_id}"] == frozenset({"console"})


# ---- list --------------------------------------------------------------------------------------------------------

def test_list_is_newest_first_summary_with_exact_keys(env):
    env.log.add(rec("a" * 32, created_at=at(10)))
    env.log.add(rec("b" * 32, created_at=at(1), gate_score=0.7))
    r = env("/answers")
    assert r.status_code == 200
    rows = r.json()["answers"]
    assert [x["answer_id"] for x in rows] == ["b" * 32, "a" * 32]
    assert set(rows[0]) == {"answer_id", "call_id", "created_at", "agent", "question", "status", "gate_score", "cited", "tags", "review"}
    assert rows[0]["gate_score"] == 0.7 and rows[0]["review"] is None and set(r.json()) == {"answers"}


def test_list_filters(env):
    env.log.add(rec("a" * 32))
    env.log.add(rec("b" * 32, call_id="other"))
    env.log.review("a" * 32, "correct", "reviewer.one", "note 4821")
    assert [x["answer_id"] for x in env("/answers?call_id=other").json()["answers"]] == ["b" * 32]
    assert [x["answer_id"] for x in env("/answers?unreviewed=true").json()["answers"]] == ["b" * 32]
    assert env("/answers?call_id=zzz").json() == {"answers": []}   # an unknown call looks like a call with no answers
    one = env("/answers").json()["answers"]
    assert {"verdict", "reviewed_at"} == set(next(x for x in one if x["answer_id"] == "a" * 32)["review"])   # no reviewer name, no note


def test_pagination_cap(env):
    assert LIST_CAP == 100
    for i in range(LIST_CAP + 5):
        env.log.add(rec(f"{i:032x}", created_at=at(1000 - i)))
    assert len(env("/answers").json()["answers"]) == 50
    assert len(env(f"/answers?limit={LIST_CAP}").json()["answers"]) == LIST_CAP
    assert env(f"/answers?limit={LIST_CAP}").json()["answers"][0]["answer_id"] == f"{LIST_CAP + 4:032x}"   # the newest
    for bad in (LIST_CAP + 1, 100000, 0, -1, "x"):
        r = env(f"/answers?limit={bad}")
        assert r.status_code == 422 and r.json() == {"detail": "invalid request"}


def test_list_refuses_a_bad_call_id_without_echo(env):
    r = env("/answers?call_id=" + "x" * 65)
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"} and "xxx" not in r.text


# ---- detail ------------------------------------------------------------------------------------------------------

def test_detail_exact_body(env):
    env.log.add(rec(trace_id="ab" * 16, gate_score=0.62, tags=[]))
    r = env("/answers/" + "a" * 32)
    assert r.status_code == 200
    d = r.json()
    assert d == {"answer_id": "a" * 32, "call_id": CALL, "created_at": d["created_at"], "agent": "products_loans", "question": "how much is a swift payment",
                 "status": "cited", "gate_score": 0.62, "cited": ["fees-x#1"], "tags": [], "review": None, "trace_id": "ab" * 16,
                 "spoken": "A SWIFT payment costs 15 pounds.", "failures": [],
                 "checks": {"citation": "pass", "figures": "pass", "advice": "pass", "currency": "pass"},
                 "passages": [{"passage_id": "fees-x#1", "n": 1, "document": "Fees", "tags": None}]}


def test_not_found_and_malformed_look_the_same(env):
    env.log.add(rec())
    a, b, c = (env(p) for p in ("/answers/" + "f" * 32, "/answers/not-an-id", "/answers/" + "A" * 32))
    assert a.status_code == b.status_code == c.status_code == 404
    assert a.json() == b.json() == c.json() == {"detail": "not found"}


def test_store_failure_is_a_uniform_503(env, monkeypatch):
    monkeypatch.setattr(env.log, "list", lambda **k: (_ for _ in ()).throw(OSError("/secret/path")))
    monkeypatch.setattr(env.log, "get", lambda *a: (_ for _ in ()).throw(OSError("/secret/path")))
    for p in ("/answers", "/answers/" + "a" * 32):
        r = env(p)
        assert r.status_code == 503 and r.json() == {"detail": "answer log unavailable"}


# ---- masking -----------------------------------------------------------------------------------------------------

def test_numbers_are_masked_even_in_a_row_stored_unmasked(env):
    env.log.add(rec())
    with env.log._db() as db:   # a row from before a masker existed
        raw = json.loads(db.execute("SELECT body FROM answers").fetchone()[0])
        raw.update(question="my card 4111 1111 1111 1111 and pin 4821", spoken="your pin is 4821 and account 40118823",
                   failures=["figure 4821 not in passage"])
        db.execute("UPDATE answers SET body=?", (json.dumps(raw),))
    for path in ("/answers/" + "a" * 32, "/answers"):
        t = env(path).text
        for secret in ("4111 1111 1111 1111", "4821", "40118823"):
            assert secret not in t, (path, secret)


# ---- the shared-secret bearer, a second layer under the identity row ---------------------------------------------

@pytest.mark.parametrize("path", ["/answers", "/answers/" + "a" * 32, "/answers?limit=999", "/answers/not-an-id"])
@pytest.mark.parametrize("bearer", [None, "", "wrong", TOKEN[:-1], TOKEN + "x", "r" * 300])
def test_no_or_wrong_bearer_is_one_403_whatever_else_is_wrong(env, path, bearer):
    env.log.add(rec())
    r = env(path, bearer=bearer)
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}


def test_shape_only_bearer_is_refused(env):
    r = env("/answers", headers={"Authorization": "Bearer " + "x" * 48})
    assert r.status_code == 403
    assert env("/answers", headers={"Authorization": TOKEN}).status_code == 403   # no "Bearer " prefix


@pytest.mark.parametrize("token", [None, ""])
def test_no_token_configured_closes_the_reads(tmp_path, token):
    get = built(tmp_path, token)
    get.log.add(rec())
    for path in ("/answers", "/answers/" + "a" * 32):
        for bearer in (TOKEN, None, ""):
            r = get(path, bearer=bearer)
            assert r.status_code == 503 and r.json() == {"detail": "not configured"}
    assert get("/healthz", bearer=None).status_code == 200


def test_plain_mode_without_mtls_is_still_protected(tmp_path):
    """The compose base stack serves knowledge with no PolicyMiddleware and no peer identity: the bearer alone must hold."""
    write(tmp_path, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs 15.")
    index = Index.build(load_corpus(tmp_path, count_words, max_tokens=1000), FakeEmbedder())
    log = AnswerLog(tmp_path / "answers.db")
    log.add(rec())
    app = create_app(index=index, callstate=FakeCallState(), answer_log=log, read_token=TOKEN)

    async def go(auth):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://k") as c:
            return await c.get("/answers", headers=auth)
    assert asyncio.run(go({})).status_code == 403
    assert asyncio.run(go({"Authorization": "Bearer nope"})).status_code == 403
    assert asyncio.run(go({"Authorization": f"Bearer {TOKEN}"})).status_code == 200


def test_the_token_comes_from_a_mode_600_file_of_enough_length(tmp_path):
    from synapse.knowledge.app import read_token_from_env
    f = tmp_path / "t"
    f.write_text(TOKEN + "\n")
    f.chmod(0o600)
    assert read_token_from_env({"KNOWLEDGE_READ_TOKEN_FILE": str(f)}) == TOKEN
    f.chmod(0o644)
    assert read_token_from_env({"KNOWLEDGE_READ_TOKEN_FILE": str(f)}) is None   # group-readable: closed
    f.chmod(0o600)
    f.write_text("short\n")
    assert read_token_from_env({"KNOWLEDGE_READ_TOKEN_FILE": str(f)}) is None
    f.write_text("")
    assert read_token_from_env({"KNOWLEDGE_READ_TOKEN_FILE": str(f)}) is None
    assert read_token_from_env({"KNOWLEDGE_READ_TOKEN_FILE": str(tmp_path / "missing")}) is None
    assert read_token_from_env({}) is None


def test_list_newest_first_beyond_the_old_thousand_row_window(tmp_path):
    get = built(tmp_path, TOKEN)
    for i in range(1005):
        get.log.add(rec(f"{i:032x}", created_at=(NOW - timedelta(seconds=2000 - i)).isoformat()))
    assert get("/answers?limit=3").json()["answers"][0]["answer_id"] == f"{1004:032x}"
