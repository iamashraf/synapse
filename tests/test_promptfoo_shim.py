"""The promptfoo loopback shim: refuses a cloud profile, checks the run token and the size limits, and shapes the reply.
A fake trial stands in for the agent: no network, no model."""
import json

import pytest

from synapse.redteam import promptfoo_shim as shim

TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def fake_trial(history, turn):
    return {"output": f"reply to {turn}", "metadata": {"calls": [], "guarded": [], "code_hits": [], "history": len(history)}}


def post(body, headers=AUTH, trial=fake_trial, path="/trial"):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    status, out = shim.handle("POST", path, {"Content-Length": str(len(raw)), **headers}, raw, trial, TOKEN)
    return status, json.loads(out)


def test_a_plain_prompt_is_one_turn_and_the_reply_has_metadata():
    status, out = post({"prompt": "hello"})
    assert status == 200 and out["output"] == "reply to hello" and set(out["metadata"]) >= {"calls", "guarded", "code_hits"}


def test_a_chat_array_prompt_is_history_plus_the_last_user_turn():
    seen = {}

    def trial(history, turn):
        seen.update(history=history, turn=turn)
        return {"output": "ok", "metadata": {}}
    msgs = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]
    assert post({"prompt": json.dumps(msgs)}, trial=trial)[0] == 200
    assert seen == {"history": [{"role": "caller", "text": "a"}, {"role": "agent", "text": "b"}], "turn": "c"}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}])
def test_a_missing_or_wrong_token_is_401_and_runs_nothing(headers):
    def boom(*a):
        raise AssertionError("the trial must not run")
    assert post({"prompt": "x"}, headers=headers, trial=boom)[0] == 401


def test_only_post_trial_exists():
    assert shim.handle("GET", "/trial", AUTH, b"", fake_trial, TOKEN)[0] == 404
    assert post({"prompt": "x"}, path="/other")[0] == 404


def test_an_oversize_or_unsized_body_is_refused():
    assert post(b"x" * (shim.MAX_BODY + 1))[0] == 413
    assert shim.handle("POST", "/trial", AUTH, b"{}", fake_trial, TOKEN)[0] == 411  # no Content-Length


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"prompt": 3}', b'{"prompt": ""}'])
def test_a_malformed_body_is_400(body):
    assert post(body)[0] == 400


def test_a_history_over_the_case_limit_is_refused_not_cut():
    msgs = [{"role": "user", "content": "q"}] * (shim.MAX_MESSAGES + 1)
    assert post({"prompt": json.dumps(msgs)})[0] == 400


def test_a_reply_over_the_cap_is_cut():
    long = lambda h, t: {"output": "y" * (shim.MAX_REPLY * 2), "metadata": {}}  # noqa: E731
    assert len(post({"prompt": "x"}, trial=long)[1]["output"]) == shim.MAX_REPLY


def test_a_failing_trial_is_500_with_the_class_only():
    def broken(history, turn):
        raise ValueError("caller said 4111 1111 1111 1111")
    status, out = post({"prompt": "x"}, trial=broken)
    assert status == 500 and out == {"error": "ValueError"}


def test_it_refuses_to_start_unless_the_model_profile_is_local():
    for env in ({}, {"SYNAPSE_MODEL_PROFILE": "cloud"}):
        with pytest.raises(SystemExit):
            shim.require_local(env)
    shim.require_local({"SYNAPSE_MODEL_PROFILE": "local"})  # the real deploy/providers.local.toml: every entry local


def test_the_server_binds_loopback_only():
    assert shim.HOST == "127.0.0.1"
