"""POST /answers against the real call-state app: the worker's X-Caller-Sid is forwarded, so check_caller passes for the
caller's own participant and still refuses a missing or foreign sid."""
import httpx
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app as callstate_app
from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import HttpCallState, create_app
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from test_answerlog import rec
from test_callstate import FakeDispatcher, new_call, page, worker
from test_knowledge_app import FakeEmbedder, count_words, write


def build(tmp_path):
    cs = page(callstate_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), dispatch_sleep=lambda s: None))
    call = new_call(cs)
    call["worker_token"] = cs.app.state.calls[call["call_id"]]["worker_token"]  # the browser never sees it
    assert cs.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=worker(call)).status_code == 200

    def bridge(request):  # knowledge's HttpCallState talks to the real call-state app
        r = cs.get(request.url.path, headers={k: v for k, v in request.headers.items() if k in ("authorization", "x-caller-sid")})
        return httpx.Response(r.status_code, content=r.content)
    write(tmp_path, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs £15.")
    index = Index.build(load_corpus(tmp_path, count_words, max_tokens=1000), FakeEmbedder())
    log = AnswerLog(tmp_path / "answers.db")
    k = TestClient(create_app(index=index, callstate=HttpCallState("http://cs", transport=httpx.MockTransport(bridge)), answer_log=log))
    return cs, k, call, log


def post_answer(k, call, sid=None):
    h = {"Authorization": f"Bearer {call['worker_token']}", **({"X-Caller-Sid": sid} if sid else {})}
    return k.post("/answers", json=rec(call_id=call["call_id"]).model_dump(mode="json"), headers=h)


def test_answer_is_stored_when_the_workers_sid_is_forwarded(tmp_path):
    _, k, call, log = build(tmp_path)
    assert post_answer(k, call, "PA_first").json() == {"stored": True}
    assert len(log.list()) == 1


def test_answer_refused_without_or_with_a_foreign_sid(tmp_path):
    _, k, call, log = build(tmp_path)
    assert post_answer(k, call).status_code == 403
    assert post_answer(k, call, "PA_thief").status_code == 403
    assert log.list() == []


def test_state_still_refuses_a_missing_or_foreign_sid_and_other_tokens(tmp_path):
    cs, _, call, _ = build(tmp_path)
    url = f"/calls/{call['call_id']}/state"
    token = {"Authorization": f"Bearer {call['worker_token']}"}
    assert cs.get(url, headers=token).json() == {"detail": "caller sid required", "code": "caller_sid_required"}
    assert cs.get(url, headers={**token, "X-Caller-Sid": "PA_thief"}).json() == {"detail": "caller sid mismatch"}
    assert cs.get(url, headers={"Authorization": "Bearer wrong", "X-Caller-Sid": "PA_first"}).status_code in (401, 403)
    assert cs.get(url, headers={"X-Caller-Sid": "PA_first"}).status_code in (401, 403)
    assert cs.get(url, headers={**token, "X-Caller-Sid": "PA_first"}).status_code == 200
