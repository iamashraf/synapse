"""A spoken answer to the chat gate's ask: POST /calls/{id}/chat/voice takes one PCM clip only while an ask is open. The
stored row is the same placeholder as a typed secret; the clip is held in memory for the worker only, and dropped as the raw text is."""
import base64

from test_chat_expect import HOLD, ack, build, env, expect, inbound  # noqa: F401  (env is a fixture)

PCM = b"\x01\x00" * 16000  # one second of 16 kHz mono PCM16


def speak(c, call, pcm=PCM, token=None):
    return c.post(f"/calls/{call['call_id']}/chat/voice", json={"audio": base64.b64encode(pcm).decode()},
                  headers={"X-Keypad-Token": call["keypad_token"] if token is None else token})


def test_a_clip_is_stored_as_the_placeholder_and_read_once_by_the_worker(env, tmp_path):
    c, clk, call = env
    expect(c, call, "id")
    assert speak(c, call).json() == {"state": "sent"}
    rows = inbound(c, call)
    assert [(r["text"], r["secret"]) for r in rows] == [(HOLD["id"], "id")]
    assert base64.b64decode(rows[0]["audio"]) == PCM and "raw" not in rows[0]
    assert "chat_expect" not in c.app.state.calls[call["call_id"]]  # one answer per ask, as typed
    rows_text = repr(c.app.state.store.inbound_after(call["call_id"], 0, limit=1000)) + (tmp_path / "audit.jsonl").read_text()
    assert "audio" not in rows_text
    ack(c, call, rows[0]["id"])
    assert "audio" not in inbound(c, call)[0] and not c.app.state.chat_raw


def test_without_an_ask_a_clip_is_refused_and_nothing_is_stored(env):
    c, clk, call = env
    assert speak(c, call).status_code == 409
    expect(c, call, "dob")
    clk.t += 361  # the ask expired
    assert speak(c, call).status_code == 409
    assert inbound(c, call) == []


def test_only_the_calls_own_caller_and_only_a_well_formed_clip(env):
    c, clk, call = env
    expect(c, call, "code")
    assert speak(c, call, token="nope").status_code in (401, 403)
    assert speak(c, call, pcm=b"\x01").status_code == 422  # odd length is not PCM16
    assert speak(c, call, pcm=b"\x01\x00" * 100).status_code == 422  # too short to hold an answer
    assert speak(c, call, pcm=b"\x01\x00" * 16000 * 9).status_code == 413  # past 8 s: the body cap
    assert c.post(f"/calls/{call['call_id']}/chat/voice", json={"audio": "not base64!"},
                  headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 422
    assert inbound(c, call) == [] and "chat_expect" in c.app.state.calls[call["call_id"]]  # a refused clip spends no ask


def test_a_voice_call_and_the_flag_off_have_no_such_route(tmp_path, monkeypatch):
    c, clk, call = build(tmp_path, monkeypatch, flag=False)
    assert speak(c, call).status_code in (404, 405)


def test_the_clip_is_dropped_on_call_end(env):
    c, clk, call = env
    expect(c, call, "dob")
    speak(c, call)
    assert c.post(f"/calls/{call['call_id']}/closed", headers=call["worker"]).status_code == 200
    assert not c.app.state.chat_raw
