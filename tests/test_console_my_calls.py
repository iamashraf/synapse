"""GET /api/agent/calls: My calls, the session user's own handled calls from call-state's /staff/escalations/handled."""
import httpx
import pytest

from console_fixtures import CARD, SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState

ROW = {"call": "4821", "channel": "voice", "line": "lost_card_line", "at": "2026-11-27T10:00:00Z", "seconds": 95, "state": "ended",
       "disposition": "resolved", "taken_over": False, "not_connected": False, "summary": True, "transferred_to": None}
PAGE = {"items": [ROW], "total": 1, "offset": 0, "limit": 20}


class Handled:
    def __init__(self, body=PAGE, status=200):
        self.seen, self.body, self.status = [], body, status

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.seen.append((req.method, req.url.path, req.url.query.decode(), req.headers.get("x-staff-user")))
        return httpx.Response(self.status, json=self.body)


@pytest.fixture
def cs():
    return Handled()


@pytest.fixture
def env(tmp_path, cs):
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(cs.handler))
    return Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))


def rows(env):
    return [(x["action"], x["outcome"], x["reason"]) for x in env.audit.rows if x["action"] == "agent.calls_read"]


def test_an_agent_and_a_supervisor_read_their_own_page_by_session_name_never_a_browser_one(env, cs):
    for c, name in ((env.agent, "ann"), (env.sup, "sam")):
        r = c.get("/api/agent/calls?offset=20&user=mallory", headers={"X-Staff-User": "mallory"})
        assert r.status_code == 200 and r.json() == PAGE
        assert cs.seen[-1] == ("GET", "/staff/escalations/handled", "offset=20", name)


def test_an_admin_gets_the_same_refusal_as_any_role_without_the_desk(env, cs):
    r = env.admin.get("/api/agent/calls")
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden" and cs.seen == []


def test_the_first_view_in_a_session_is_audited_once(env):
    for _ in range(3):
        assert env.agent.get("/api/agent/calls").status_code == 200
    assert rows(env) == [("agent.calls_read", "success", "ok")]
    env.session("ann").get("/api/agent/calls")  # a new session: its first view
    assert len(rows(env)) == 2


def test_reads_are_rate_limited_per_session_and_the_refusal_is_audited(env, cs):
    codes = [env.agent.get("/api/agent/calls").status_code for _ in range(21)]
    assert codes[:20] == [200] * 20 and codes[20] == 429
    assert rows(env)[-1] == ("agent.calls_read", "denied", "rate_limit") and len(cs.seen) == 20


@pytest.mark.parametrize("bad", ["-1", "10001", "x"])
def test_a_bad_offset_never_reaches_call_state(env, cs, bad):
    assert env.agent.get(f"/api/agent/calls?offset={bad}").status_code == 422 and cs.seen == []


def via(tmp_path, body):
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(Handled(body).handler))
    return Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET))).agent.get("/api/agent/calls")


@pytest.mark.parametrize("item", [{**ROW, "call": "c" * 32}, {**ROW, "disposition": "free text"}, {**ROW, "seconds": True}])
def test_a_value_outside_the_shape_is_a_503_never_passed_on(tmp_path, item):
    r = via(tmp_path, {**PAGE, "items": [item]})
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"


def test_a_field_call_state_adds_is_dropped(tmp_path):
    r = via(tmp_path, {**PAGE, "items": [{**ROW, "customer_id": "C1001", "summary_text": CARD}]})
    assert r.status_code == 200 and r.json() == PAGE


def test_a_line_that_reads_as_a_number_is_masked(tmp_path):
    r = via(tmp_path, {**PAGE, "items": [{**ROW, "line": f"line_{CARD.replace(' ', '')}"}]})
    assert r.status_code == 200 and CARD.replace(" ", "") not in r.text


def test_a_queue_name_with_spaces_reaches_the_page(tmp_path):
    r = via(tmp_path, {**PAGE, "items": [{**ROW, "disposition": "transferred", "transferred_to": "Card disputes"}]})
    assert r.status_code == 200 and r.json()["items"][0]["transferred_to"] == "Card disputes"
