from contextlib import contextmanager

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from synapse.callstate.ctx import Ctx
from synapse.callstate.transcript_routes import router

KEYPAD, WORKER = "kP4x9Qm2LpV7sWd4Yc8Zr1Ab", "wT3x9Qm2LpV7sWd4Yc8Zr1Cd"
CARD = "4111111111111111"
NOW = 1_794_592_800.0  # 2026-11-13T18:00:00Z


def make(state="active"):
    call = {"id": "c1", "state": state, "keypad_token": KEYPAD, "worker_token": WORKER}

    @contextmanager
    def mutate(call_id):
        yield call

    def worker_call(call_id, authorization):
        if authorization != f"Bearer {WORKER}":
            raise HTTPException(403, "forbidden")
        return call

    ctx = Ctx(store=None, mutate=mutate, worker_call=worker_call, fresh=None, fresh_all=None, flow_view=None,
              audit=lambda *a: None, wall=lambda: NOW,
              gate=lambda action: Depends(lambda: None), check_caller=lambda *a, **k: None)
    app = FastAPI()

    @app.exception_handler(RequestValidationError)
    def invalid(request, exc):  # same body as create_app's handler
        return JSONResponse({"detail": "invalid request"}, status_code=422)

    app.include_router(router(ctx))
    return TestClient(app), call


def post(client, body, token=WORKER):
    return client.post("/calls/c1/transcript", json=body, headers={"Authorization": f"Bearer {token}"})


def test_stores_line_with_utc_timestamp():
    c, call = make()
    assert post(c, {"who": "caller", "text": "hello", "seq": 0}).status_code == 204
    assert call["transcript"] == [{"seq": 0, "at": "2026-11-13T18:00:00Z", "who": "caller", "text": "hello", "final": True}]


@pytest.mark.parametrize("text", [f"card {CARD}", "my pin is 4821", f"token {KEYPAD}", f"x {WORKER} y",
                                  "pin one two three four"])
def test_secrets_never_stored(text):
    c, call = make()
    assert post(c, {"who": "caller", "text": text, "seq": 0}).status_code == 204
    stored = call["transcript"][0]["text"]
    for bad in (CARD, "4821", KEYPAD, WORKER, "one two three four"):
        assert bad not in stored


def test_repeat_seq_is_idempotent():
    c, call = make()
    post(c, {"who": "caller", "text": "a", "seq": 0})
    assert post(c, {"who": "agent", "text": "b", "seq": 0}).status_code == 204
    assert len(call["transcript"]) == 1 and call["transcript"][0]["text"] == "a"


def test_ended_call_409():
    c, call = make("ended")
    r = post(c, {"who": "caller", "text": "a", "seq": 0})
    assert r.status_code == 409 and "transcript" not in call


@pytest.mark.parametrize("body", [{"who": "bot", "text": "a", "seq": 0}, {"who": "agent", "text": "x" * 2001, "seq": 0},
                                  {"who": "agent", "text": "a", "seq": -1},
                                  {"who": "agent", "text": "a", "seq": 0, "extra": 1}])
def test_bad_body_422(body):
    c, call = make()
    r = post(c, body)
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"} and "transcript" not in call


def test_wrong_token_403():
    c, call = make()
    assert post(c, {"who": "caller", "text": "a", "seq": 0}, token="nope").status_code == 403
    assert "transcript" not in call


def test_a_card_number_straddling_the_cut_is_masked_before_it_is_cut():  # mutation: cut before mask must fail this
    from synapse.callstate.transcript import MAX_TEXT
    c, call = make()
    text = "x" * (MAX_TEXT - 9) + " 4111 1111 1111 1111 tail"
    assert post(c, {"who": "caller", "text": text, "seq": 0}).status_code == 204
    stored = call["transcript"][0]["text"]
    assert len(stored) <= MAX_TEXT and not any(f in stored for f in ("4111", "1111111", "11111111"[:5]))
