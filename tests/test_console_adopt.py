"""Bind fails closed: never 200 unless call-state reports the line adopted (verified, same flow, version and sha256)."""
import json

import pytest

from console_fixtures import Env, FakeCallState, calls_env
from test_console_lines import NAME, bind, code, env_with_line, pins


def adopted(env, version="v002", **over):
    sha = env.admin.get(f"/api/flows/{NAME}/versions/{version}").json()["sha256"]
    env.cs.lines_map = {"main": {"flow": NAME, "version": version, "sha256": sha, "exposure": "public"}}
    env.cs.lines_map["main"].update(over)


def with_calls(tmp_path):
    cs = FakeCallState()
    from synapse.console.calls_api import CallsConfig
    env = env_with_line(tmp_path, calls=CallsConfig(client=cs, poll_interval=60), fail_closed=True)
    env.cs = cs
    return env


def test_without_call_state_a_bind_is_503_not_configured_and_put_back(tmp_path):
    env = env_with_line(tmp_path, fail_closed=True)
    r = bind(env.admin)
    assert r.status_code == 503 and code(r) == "not_configured" and pins(env) == {"main": (NAME, "v001")}
    assert env.audit.rows[-1]["reason"] == "bind_refused"


def test_adopted_binding_is_200(tmp_path):
    env = with_calls(tmp_path)
    adopted(env)
    assert bind(env.admin).status_code == 200 and pins(env) == {"main": (NAME, "v002")}


@pytest.mark.parametrize("change", [{"verified": False}, {"version": "v001"}, {"sha256": "f" * 64}, {"flow": "other"}])
def test_not_adopted_is_409_and_put_back(tmp_path, change):
    env = with_calls(tmp_path)
    adopted(env)
    if "verified" in change:
        env.cs.verified = False
    else:
        env.cs.lines_map["main"].update(change)
    r = bind(env.admin)
    assert r.status_code == 409 and code(r) == "bind_refused" and r.json()["error"]["details"] == {"reasons": ["not_adopted"]}
    assert pins(env) == {"main": (NAME, "v001")}


def test_p1_p2_unavailable_is_503_dependency_down_never_ok(tmp_path):
    env = with_calls(tmp_path)
    env.cs.down = True  # the routes 404 or the service is down: the same outcome
    r = bind(env.admin)
    assert r.status_code == 503 and code(r) == "dependency_down" and pins(env) == {"main": (NAME, "v001")}
