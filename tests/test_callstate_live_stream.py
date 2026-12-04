"""The customer stream carries the live transcript: partial and speaking frames for the caller's own call, voice calls too."""
import asyncio
import json


from synapse.callstate import chat_routes
from test_callstate_chat_stream import end, frames, messages, new_call, next_frame, say, stream
from test_callstate_store import client, make_app


def partial(app, call, who="agent", seg="aaa", rev=0, text="hello there ", held=False):
    r = client(app).post(f"/calls/{call['call_id']}/partial", json={"who": who, "seg": seg, "rev": rev, "text": text, "held": held},
                         headers={"Authorization": f"Bearer {call['worker_token']}"})
    assert r.status_code == 204, r.text


def speaking(app, call, who, on):
    r = client(app).post(f"/calls/{call['call_id']}/speaking", json={"who": who, "on": on},
                         headers={"Authorization": f"Bearer {call['worker_token']}"})
    assert r.status_code == 204, r.text


def of(text, kind):
    return [json.loads(f["data"]) for f in frames(text) if f.get("event") == kind]


def test_a_voice_call_streams_its_own_transcript_now(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app, "voice")
    client(app).post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_1"}, headers={"Authorization": f"Bearer {call['worker_token']}"})
    end(app, call)
    assert stream(app, call).status_code == 200


def test_a_partial_and_who_is_speaking_reach_the_caller_masked(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_routes, "POLL_S", 0.01)
    app = make_app(tmp_path)
    call = new_call(app)
    ctx = app.state.ctx

    async def body():
        gen = chat_routes.stream(ctx, call["call_id"], -1)
        assert (await next_frame(gen))["event"] == "state"
        speaking(app, call, "caller", True)
        f = await next_frame(gen)
        assert f["event"] == "speaking" and json.loads(f["data"]) == {"role": "caller", "on": True}
        partial(app, call, text="your card ends 4 1 1 7 and the ")
        f = await next_frame(gen)
        d = json.loads(f["data"])
        assert f["event"] == "partial" and d["role"] == "assistant" and d["seg"] == "aaa" and "id" not in f
        assert not any(ch.isdigit() for ch in d["text"])
        partial(app, call, rev=1, text="your card ends 4 1 1 7 and the fee is ")
        assert json.loads((await next_frame(gen))["data"])["rev"] == 1
        say(app, call, 0, "agent", "your card ends 4117 and the fee is waived")
        f = await next_frame(gen)
        assert f["event"] == "message"
        assert "4117" not in f["data"]
        await gen.aclose()

    asyncio.run(body())


def test_the_final_message_carries_seg_and_truncated(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    r = client(app).post(f"/calls/{call['call_id']}/transcript", json={"who": "agent", "text": "I can", "seq": 0, "seg": "abc", "truncated": True},
                         headers={"Authorization": f"Bearer {call['worker_token']}"})
    assert r.status_code == 204
    end(app, call)
    [(_, d)] = messages(stream(app, call).text)
    assert d["seg"] == "abc" and d["truncated"] is True


def test_partials_from_a_replay_are_not_sent_after_the_end(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    partial(app, call)
    end(app, call)
    assert of(stream(app, call).text, "partial") == []


def test_a_voice_calls_stream_is_refused_without_its_own_keypad_token(tmp_path):
    app = make_app(tmp_path)
    v, other = new_call(app, "voice"), new_call(app, "voice")
    assert stream(app, v, token="nope").status_code == 403
    assert stream(app, v, token=other["keypad_token"]).status_code == 403
    assert stream(app, v, token="").status_code == 403
