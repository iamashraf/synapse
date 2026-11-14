"""The transcript route takes a larger bounded body (2000 characters at up to 4 bytes); every other route keeps 4096."""
import asyncio
import json
import logging

import httpx
import pytest

from synapse.callstate.app import TRANSCRIPT_MAX_BODY
from synapse.workers.common import CallStateClient
from test_callstate_staff_wiring import ORIGIN, build, new, w

HDR = {"content-type": "application/json"}


def post(c, call, text, **kw):
    body = json.dumps({"who": "caller", "text": text, "seq": 0}, ensure_ascii=False).encode()
    return c.post(f"/calls/{call['call_id']}/transcript", content=body, headers={**HDR, **w(call), **kw})


def rows(tmp_path):
    return [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]


def test_the_constant_is_12_kib():
    assert TRANSCRIPT_MAX_BODY == 12288


@pytest.mark.parametrize("text", ["中" * 1400, "😀" * 1100, "𝟙" * 2000])
def test_a_non_ascii_line_within_2000_characters_is_stored(tmp_path, monkeypatch, text):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    assert len(text.encode()) > 4096
    assert post(c, call, text).status_code == 204
    stored = app.state.calls[call["call_id"]]["transcript"][0]["text"]
    assert stored == ("[number withheld]" if text[0] == "𝟙" else text[:500])  # masked (digit runs), then cut to MAX_TEXT


def test_a_body_past_the_transcript_limit_is_413(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    assert post(c, call, "x" * (TRANSCRIPT_MAX_BODY + 1)).status_code == 413


@pytest.mark.parametrize("route,body", [("verify", {"a": 1}), ("handoff", {"to": "x"})])
def test_other_routes_keep_4096(tmp_path, monkeypatch, route, body):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    big = json.dumps({**body, "pad": "x" * 5000}).encode()
    assert c.post(f"/calls/{call['call_id']}/{route}", content=big, headers={**HDR, **w(call)}).status_code == 413


def test_the_refusal_row_has_call_id_and_size_and_never_the_text(tmp_path, monkeypatch, caplog):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    caplog.set_level(logging.DEBUG)
    secret = "zebra-plum-7731"
    assert post(c, call, secret + "x" * TRANSCRIPT_MAX_BODY).status_code == 413
    refused = [r for r in rows(tmp_path) if r["reason"] == "body_too_large"]
    assert len(refused) == 1 and refused[0]["call_id"] == call["call_id"] and refused[0]["outcome"] == "refused"
    assert refused[0]["size"] > TRANSCRIPT_MAX_BODY
    assert secret not in (tmp_path / "audit.jsonl").read_text() and secret not in caplog.text


def test_oversized_refusals_are_folded(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    for _ in range(5):
        assert post(c, call, "x" * TRANSCRIPT_MAX_BODY).status_code == 413
    assert len([r for r in rows(tmp_path) if r["reason"] == "body_too_large"]) == 1


def test_a_chunked_oversized_body_is_refused_and_logged_too(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    gen = (b"x" * 4096 for _ in range(4))
    r = c.post(f"/calls/{call['call_id']}/transcript", content=gen, headers={**HDR, **w(call)})
    assert r.status_code == 413
    assert [r["call_id"] for r in rows(tmp_path) if r["reason"] == "body_too_large"] == [call["call_id"]]


def test_a_non_hex_call_id_is_refused_without_a_row_naming_it(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    new(c, app)
    r = c.post("/calls/not-a-call/transcript", content=b"x" * 5000, headers=HDR)
    assert r.status_code == 413
    assert not [x for x in rows(tmp_path) if x["reason"] == "body_too_large"]


def test_the_worker_client_sends_a_2000_character_cjk_line(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)

    async def go():
        t = httpx.ASGITransport(app=app)
        client = CallStateClient(call["call_id"], call["worker_token"], agent="front_door", base_url=ORIGIN, transport=t)
        client._http.headers["Origin"] = ORIGIN
        client.caller_sid = "PA_first"  # the identity gate on this branch needs the caller sid
        try:
            return await client.transcript("caller", "中" * 2000)
        finally:
            await client.aclose()
    assert asyncio.run(go()) == 0  # the seq used
    assert len(app.state.calls[call["call_id"]]["transcript"][0]["text"]) == 500


def test_unauthenticated_oversize_posts_leave_no_row_and_no_table_entry(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    real = new(c, app)
    before = len(app.state.refusals)
    for i in range(300):
        assert c.post(f"/calls/{i:032x}/transcript", content=b"x" * (TRANSCRIPT_MAX_BODY + 1), headers=HDR).status_code == 413
    bad = {"Authorization": "Bearer wrong-token"}
    assert c.post(f"/calls/{real['call_id']}/transcript", content=b"x" * (TRANSCRIPT_MAX_BODY + 1), headers={**HDR, **bad}).status_code == 413
    assert c.post(f"/calls/{real['call_id']}/transcript", content=b"x" * (TRANSCRIPT_MAX_BODY + 1), headers=HDR).status_code == 413
    assert len(app.state.refusals) == before
    assert not [r for r in rows(tmp_path) if r["reason"] == "body_too_large"]
    assert post(c, real, "x" * TRANSCRIPT_MAX_BODY).status_code == 413  # the right token: one row, folded
    assert post(c, real, "x" * TRANSCRIPT_MAX_BODY).status_code == 413
    assert [r["call_id"] for r in rows(tmp_path) if r["reason"] == "body_too_large"] == [real["call_id"]]


@pytest.mark.parametrize("method,path", [("POST", "/x/calls/{id}/transcript"), ("POST", "/calls/{id}/transcript/x"),
                                         ("GET", "/calls/{id}/transcript"), ("PUT", "/calls/{id}/transcript")])
def test_only_post_on_the_exact_transcript_path_gets_the_larger_limit(tmp_path, monkeypatch, method, path):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    r = c.request(method, path.format(id=call["call_id"]), content=b"x" * 5000, headers=HDR)
    assert r.status_code == 413 and r.json() == {"detail": "request body too large"}


def test_a_5000_digit_content_length_is_413_not_500(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    r = c.post(f"/calls/{call['call_id']}/verify", content=b"{}", headers={**HDR, "content-length": "9" * 5000})
    assert r.status_code == 413
