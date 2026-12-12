"""callstate-2:L3: a console publish waits for call-state to adopt the set; a failed adopt never undoes a committed publish."""
from console_fixtures import Env
from synapse.console.callstate_client import CallStateDown
from synapse.console.flows_api import AdoptResult
from test_console_flows import NAME, base_of, url


def _publish(env):
    return env.admin.post(url(), json={"sha256": base_of(env)["sha256"]}, headers=env.admin.h)


def test_publish_calls_adopt_once_with_the_version(tmp_path):
    seen = []
    env = Env(tmp_path, "candidate", adopt=lambda flow, version: seen.append((flow, version)) or AdoptResult(False, "not_adopted"))
    assert _publish(env).status_code == 200
    assert seen == [(NAME, "v001")]


def test_a_failed_adopt_leaves_the_publish_committed(tmp_path):
    def down(flow, version):
        raise CallStateDown("down")
    env = Env(tmp_path, "candidate", adopt=down)
    r = _publish(env)
    assert r.status_code == 200 and r.json()["state"] == "active"
    assert env.events and env.events[0][0] == "flow.published"
