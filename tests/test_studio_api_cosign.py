"""The owner shell co-sign route: `scripts/studio.sh cosign` posts to it, only identity owner-cli passes (P55)."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from synapse.studio import cosign, routes as R
from synapse.studio.api import staff
from test_studio_api_foundation import Chain, Peer
from test_studio_ops import BOB, NOW, Env

PATH = R.BASE + "/cosign"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    e = Env(tmp_path)
    e.decisions = Chain()
    decider = R.studio_decider(e.decisions, wall=lambda: datetime.fromtimestamp(NOW, timezone.utc))
    app = R.build_app(e.s, None, staff.TestStaff(), decider=decider, ports={80: "internal"})
    e.http = TestClient(Peer(app), raise_server_exceptions=False)
    yield e
    e.store.close()


def approved_agent(env):
    v = env.candidate("agent", "a_one")
    env.gate(v)
    env.s.approve(v.kind, v.name, v.version, subject=BOB)  # a second person: an author may not
    return v


def post(env, body, peer="owner-cli"):
    return env.http.post(PATH, json=body, headers={"x-peer": peer} if peer else {})


def body_of(v, **over):
    return {"kind": v.kind, "name": v.name, "version": v.version, "sha": v.sha256} | over


def test_the_cli_path_is_a_route():
    assert ("POST", cosign.PATH, "studio.cosign") in {(r.method, r.path, r.action) for r in R.ROUTES}


def test_owner_cli_cosign_records_a_shell_approval_and_clears_shell_cosign(env):
    v = approved_agent(env)
    r = post(env, body_of(v))
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and "shell_cosign" not in r.json()["requirement"]["missing"]
    assert [(a.approver, a.channel) for a in env.store.approvals(v.kind, v.name, v.version)] == \
        [("bob", "browser"), ("user", "shell")]
    assert [(e.action, e.reason) for e in env.decisions.rows if e.action == "studio.cosign"][-1] == ("studio.cosign", "allowed")


@pytest.mark.parametrize("peer", ["staff-gateway", "studio-assistant", "console"])
def test_other_identities_are_refused(env, peer):
    v = approved_agent(env)
    r = post(env, body_of(v), peer=peer)
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert len(env.store.approvals(v.kind, v.name, v.version)) == 1


def test_no_peer_identity_is_401(env):
    assert post(env, body_of(approved_agent(env)), peer=None).status_code == 401


def test_wrong_sha_is_stale_hash(env):
    v = approved_agent(env)
    r = post(env, body_of(v, sha="0" * 64))
    assert r.status_code == 412 and r.json()["error"]["code"] == "stale_hash"
    assert len(env.store.approvals(v.kind, v.name, v.version)) == 1


@pytest.mark.parametrize("over", [{"user": "user"}, {"kind": "nope"}, {"name": "../x"}, {"version": "1"}, {"sha": "A" * 64}])
def test_body_is_checked_and_never_names_the_signer(env, over):
    v = approved_agent(env)
    r = post(env, body_of(v, **over))
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_request"


def test_unknown_version_is_404(env):
    r = post(env, body_of(approved_agent(env), version="v099"))
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_studio_audit_down_is_503_and_records_nothing(env):
    v = approved_agent(env)
    env.chain.down = True
    r = post(env, body_of(v))
    assert r.status_code == 503 and r.json()["error"]["code"] == "studio_unavailable"
    assert len(env.store.approvals(v.kind, v.name, v.version)) == 1


def test_no_owner_configured_refuses(env):
    v = approved_agent(env)
    env.s.owner = None
    r = post(env, body_of(v))
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert len(env.store.approvals(v.kind, v.name, v.version)) == 1
