"""The console's "propose improvement" button: the findings are collected on the server from the live version's missed
measures and its weak calls' post-call reviews, then queued at the studio as the staff member. Nothing comes from the browser."""
import json

import httpx

from synapse.console import performance, studio_api
from test_console_studio_lifecycle import Env

A = "/api/studio"
CID, OK_CID, OLD_CID = "a" * 32, "b" * 32, "c" * 32


def _row(mid, missed, value=None, target=None):
    return {"id": mid, "kind": "code", "value": value, "target": target, "blocks": True, "missed": missed}


def _patch(monkeypatch, *, missed=True, weak=True):
    async def measured(self, name, targets):
        return {"versions": [{"version": "v001", "calls": 25,
                              "measures": [_row("latency_p95", missed, 4.2, 3.0), _row("loop_rate", False, 0.0, 0.1)]},
                             {"version": "v000", "calls": 30, "measures": [_row("loop_rate", True, 0.5, 0.1)]}]}

    async def calls(self, agent):
        mine = lambda v: [{"agent": agent, "version": v}]  # noqa: E731
        return [{"call_id": CID, "review_quality": 2 if weak else 5, "agents": mine("v001")},
                {"call_id": OK_CID, "review_quality": 5, "agents": mine("v001")},
                {"call_id": OLD_CID, "review_quality": 1, "agents": mine("v000")}]

    reviewed = []

    async def review(self, cid):
        reviewed.append(cid)
        return {"status": "ok", "quality": 2, "quality_by": "left_undone", "summary": "The caller asked to block a card.",
                "went_badly": ["The agent never confirmed the block."], "questions": [{"turn": 3, "about": "Why no read-back?"}]}

    monkeypatch.setattr(performance.Reader, "__call__", measured)
    monkeypatch.setattr(performance.Reader, "calls_for", calls)
    monkeypatch.setattr(performance.Reader, "review", review)
    return reviewed


def _studio(sent):
    def studio(request):
        path = request.url.path.removeprefix(studio_api.LC_BASE)
        sent.append((request.method, path, request.content, request.headers.get("x-synapse-staff", "")))
        if path == "/blocks/agent/a_one":
            return httpx.Response(200, json={"live": {"version": "v001"}})
        if path.endswith("/v001"):
            return httpx.Response(200, json={"body": {"performance": {"measures": [{"id": "latency_p95", "target": 3, "blocks": True}]}}})
        if path.endswith("/proposal/request"):
            return httpx.Response(202, json={"agent": "a_one", "state": "queued"})
        return httpx.Response(404, json={"error": {"code": "not_found"}})
    return studio


def _env(tmp_path, sent):
    return Env(tmp_path, httpx.AsyncClient(base_url="http://studio:8804", transport=httpx.MockTransport(_studio(sent))))


def test_findings_come_from_the_live_versions_misses_and_weak_reviews_and_reach_the_studio(tmp_path, monkeypatch):
    reviewed, sent = _patch(monkeypatch), []
    env = _env(tmp_path, sent)
    r = env.send(env.login("alice"), "POST", f"{A}/agents/a_one/propose")
    assert r.status_code == 202, r.text
    assert r.json() == {"agent": "a_one", "state": "queued", "findings": 2}
    assert reviewed == [CID]  # the live version's weak call only
    ((_, _, body, who),) = [s for s in sent if s[1].endswith("/proposal/request")]
    findings = json.loads(body)["findings"]
    assert findings[0].startswith("Measure latency_p95 missed") and "4.2" in findings[0] and "25 calls" in findings[0]
    assert "never confirmed the block" in findings[1] and "Why no read-back?" in findings[1]
    assert not any("loop_rate" in f for f in findings)  # missed only on the old version
    assert who.startswith("adm-0001;")


def test_nothing_to_improve_is_refused_and_nothing_is_queued(tmp_path, monkeypatch):
    _patch(monkeypatch, missed=False, weak=False)
    sent = []
    env = _env(tmp_path, sent)
    r = env.send(env.login("alice"), "POST", f"{A}/agents/a_one/propose")
    assert r.status_code == 409 and r.json()["error"]["code"] == "nothing_to_improve", r.text
    assert not any(s[1].endswith("/proposal/request") for s in sent)


def test_only_builders_ask_for_a_proposal(tmp_path, monkeypatch):
    _patch(monkeypatch)
    sent = []
    env = _env(tmp_path, sent)
    for user in ("sam", "ann", "sue"):  # supervisor, agent, superuser
        assert env.send(env.login(user), "POST", f"{A}/agents/a_one/propose").status_code == 403, user
    assert env.send(env.login("alice"), "POST", f"{A}/agents/Not-A-Name/propose").status_code in (404, 422)
    assert not any(s[1].endswith("/proposal/request") for s in sent)
