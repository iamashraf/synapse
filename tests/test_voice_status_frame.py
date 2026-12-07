"""The chat stream's state frame carries ONE extra field, voice_status, for the caller's own call only (customer id from
the call record). Values: enrolled | not_enrolled | opted_out. No template or feature data."""
import json

import pytest
from test_callstate_chat_stream import states
from test_voice_callstate import ORIGIN, keypad, make_env, unit  # noqa: F401

from synapse.callstate.voiceprints import VoicePrints


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")
    return make_env(tmp_path, VoicePrints({"C1001": unit(0), "C1002": unit(1)}))


def chat(env, cid="C1001", verify=True):
    j = env.c.post("/calls", json={"channel": "chat"}).json()
    call = type("Call", (), {"id": j["call_id"], "keypad": j["keypad_token"]})()
    env.c.post(f"/calls/{call.id}/caller_joined", json={"sid": "PA_chat"}, headers={"Authorization": "Bearer " + env.app.state.calls[call.id]["worker_token"]})
    if verify:
        assert env.c.post(f"/calls/{call.id}/verify", json={"customer_id": cid, "pin": "4821" if cid == "C1001" else "x", "card_last4": "1111"},
                          headers={"X-Keypad-Token": call.keypad}).status_code == 200
    return call


def frame(env, call):
    env.c.post(f"/calls/{call.id}/end", headers={"X-Keypad-Token": call.keypad})
    r = env.c.get(f"/calls/{call.id}/chat/stream", headers={"X-Keypad-Token": call.keypad})
    assert r.status_code == 200
    return states(r.text)[0], r.text


def forget(env, call):
    return env.c.post(f"/calls/{call.id}/voice/forget", json={}, headers={"X-Keypad-Token": call.keypad})


def test_enrolled(env):
    assert frame(env, chat(env))[0]["voice_status"] == "enrolled"


def test_status_is_read_from_the_call_customer_not_another_customers(env):
    with env.app.state.store.tx():
        env.app.state.bank.execute("INSERT INTO voice_optout(customer_id, status, at) VALUES ('C1002','declined',1.0)")  # another customer, opted out
    f, text = frame(env, chat(env))
    assert f["voice_status"] == "enrolled" and "C1002" not in text and "unit" not in text


@pytest.mark.parametrize("tomb", ["declined", "erased"])
def test_declined_and_erased_both_read_opted_out(env, tomb):
    env.vp._t.pop("C1001")
    with env.app.state.store.tx():
        env.app.state.bank.execute("DELETE FROM voice_consent WHERE customer_id='C1001'")
        env.app.state.bank.execute("INSERT INTO voice_optout(customer_id, status, at) VALUES ('C1001',?,1.0) "
                                   "ON CONFLICT(customer_id) DO UPDATE SET status=excluded.status, at=excluded.at", (tomb,))
    assert frame(env, chat(env))[0]["voice_status"] == "opted_out"


def test_not_enrolled_when_no_template_and_no_tombstone(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")
    e = make_env(tmp_path, VoicePrints({}), consent=False)
    assert frame(e, chat(e))[0]["voice_status"] == "not_enrolled"


def test_unauthenticated_stream_gets_nothing(env):
    call = chat(env)
    for h in ({}, {"X-Keypad-Token": "nope"}, {"X-Keypad-Token": chat(env, verify=False).keypad}):
        r = env.c.get(f"/calls/{call.id}/chat/stream", headers=h)
        assert r.status_code == 403 and "voice_status" not in r.text


def test_no_customer_on_the_call_means_no_field(env):
    assert "voice_status" not in frame(env, chat(env, verify=False))[0]


def test_field_absent_without_the_enrol_flag(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNAPSE_VOICE_ENROL", raising=False)
    e = make_env(tmp_path)
    assert "voice_status" not in frame(e, chat(e))[0]


def test_the_frame_holds_only_the_one_new_field(env):
    f, _ = frame(env, chat(env))
    assert set(f) == {"state", "channel", "verification", "voice_status", "reason"}


def test_another_call_of_another_customer_does_not_see_this_ones_status(env):
    a, b = chat(env), chat(env, verify=False)
    with env.app.state.store.tx():
        env.app.state.bank.execute("INSERT INTO voice_optout(customer_id, status, at) VALUES ('C1001','erased',1.0) "
                                   "ON CONFLICT(customer_id) DO UPDATE SET status=excluded.status, at=excluded.at")
    assert "voice_status" not in frame(env, b)[0] and frame(env, a)[0]["voice_status"] == "enrolled"  # enrolled: template+consent still there


def test_erase_flips_the_next_frame_to_opted_out_and_is_not_cached(env):
    call = chat(env)
    assert forget(env, call).json() == {"deleted": True}
    assert frame(env, call)[0]["voice_status"] == "opted_out"


def test_status_flips_on_a_live_stream_after_erase(env):
    """One open stream: frame 1 enrolled, the erase, frame 2 opted_out (the tuple carries the status, so a change re-emits)."""
    import asyncio

    from synapse.callstate import chat_routes
    call = chat(env)
    chat_routes.POLL_S = 0.01

    async def run():
        gen = chat_routes.stream(env.app.state.ctx, call.id, 0)
        first = json.loads((await gen.__anext__()).split("data: ")[1])
        await asyncio.to_thread(forget, env, call)
        second = json.loads((await gen.__anext__()).split("data: ")[1])
        await gen.aclose()
        return first, second
    try:
        a, b = asyncio.run(run())
    finally:
        chat_routes.POLL_S = 0.5
    assert (a["voice_status"], b["voice_status"]) == ("enrolled", "opted_out")


def test_erase_without_strong_verification_is_refused_and_status_stays(env):
    call = chat(env, verify=False)
    assert forget(env, call).status_code == 409
    assert env.vp.has("C1001")
