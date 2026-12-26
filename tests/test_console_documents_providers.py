"""GET /api/documents/_providers (document.read): the knowledge service's grounding entries, masked, unknown keys dropped, one fixed 503;
and the upload's optional OKF v2 format, forwarded only when chosen."""
import base64
import json

import pytest

from console_fixtures import Env, PW
from test_console_documents import BODY, UPLOADED, Upstream, post
from synapse.console.documents_api import DocumentsConfig

SNAP = {"providers": [{"name": "citetrail", "ground_path": "/v1/ground", "store": "citetrail", "requires": [], "health": "ok", "breaker": "closed"},
                      {"name": "citetrail-okf", "ground_path": "/v2/ground", "store": "citetrail", "requires": [{"flag": "okf_nav", "state": "met"}],
                       "health": "ok", "breaker": "closed"}],
        "ingest_formats": ["okf_v2"]}
PATH = "/api/documents/_providers"


@pytest.fixture
def up():
    u = Upstream()
    u.routes = {("GET", "/documents/_providers"): (200, SNAP), ("POST", "/documents"): (200, UPLOADED)}
    return u


@pytest.fixture
def env(tmp_path, up):
    e = Env(tmp_path, documents=DocumentsConfig(up.client))
    e.app.state.ctx.users.add_user("root", PW, "superuser")
    e.root_client = e.session("root")
    return e


def test_the_admin_reads_the_snapshot_as_sent(env, up):
    r = env.admin.get(PATH)
    assert r.status_code == 200 and r.json() == SNAP
    assert up.seen[-1].url.path == "/documents/_providers"   # never read as a document id


def test_other_roles_are_refused_before_knowledge_is_called(env, up):
    for c in (env.sup, env.agent, env.root_client):
        assert c.get(PATH).status_code == 403
    assert up.seen == []


def test_an_unknown_key_is_dropped_and_a_bad_value_is_a_503(env, up):
    extra = json.loads(json.dumps(SNAP))
    extra["providers"][0] |= {"url": "https://user:pw@relay:8720", "secret_file": "/run/secrets/x"}
    extra["token"] = "secret"
    up.routes[("GET", "/documents/_providers")] = (200, extra)
    r = env.admin.get(PATH)
    assert r.status_code == 200 and r.json() == SNAP
    bad = json.loads(json.dumps(SNAP))
    bad["providers"][1]["requires"][0]["state"] = "maybe"
    up.routes[("GET", "/documents/_providers")] = (200, bad)
    assert env.admin.get(PATH).status_code == 503
    bad["providers"][1]["requires"][0]["state"], bad["ingest_formats"] = "met", ["zip"]
    assert env.admin.get(PATH).status_code == 503


def test_an_upstream_outage_is_the_fixed_503(env, up):
    up.routes[("GET", "/documents/_providers")] = (500, {"detail": "boom with text"})
    r = env.admin.get(PATH)
    assert r.status_code == 503 and "boom" not in r.text


def test_the_upload_body_is_byte_identical_without_a_format(env, up):
    assert post(env.admin).status_code == 200
    assert json.loads(up.seen[-1].content) == BODY   # golden: what main 115d3e1eb forwarded


def test_the_okf_v2_format_is_forwarded_when_chosen_and_a_closed_set(env, up):
    assert post(env.admin, body=BODY | {"format": "okf_v2"}).status_code == 200
    assert json.loads(up.seen[-1].content) == BODY | {"format": "okf_v2"}
    n = len(up.seen)
    assert post(env.admin, body=BODY | {"format": "markdown"}).status_code == 422
    assert len(up.seen) == n


def test_the_okf_refusal_has_its_own_words(env, up):
    up.routes[("POST", "/documents")] = (422, {"detail": "okf unavailable"})
    r = post(env.admin, body=BODY | {"format": "okf_v2"})
    assert r.status_code == 422 and "OKF v2" in r.json()["error"]["message"]
