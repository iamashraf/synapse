"""Quality review routes through the real app: shapes the web parsers accept, roles, masking, score validation, audit."""
import json
import re
import sqlite3
from pathlib import Path

import pytest

from synapse.console.callstate_client import CallStateDown, NotConfigured, Refused
from console_fixtures import CALL, CALL2, PLANTED, SAY, Env, calls_env

QUERIES = (Path(__file__).resolve().parent.parent / "synapse" / "console" / "web" / "src" / "features" / "quality" / "queries.ts").read_text()
ITEMS = ["verification", "policy", "grounding", "progress", "tone"]


@pytest.fixture
def env(tmp_path):
    e = calls_env(tmp_path)
    e.cs.scenario()
    e.cs.start(CALL2)
    return e


def scores(result="yes", comment=""):
    return [{"item": i, "score": result, "comment": comment} for i in ITEMS]


def put(c, cid=CALL, version=0, body=None):
    return c.put(f"/api/reviews/{cid}/score", json=body or {"expected_version": version, "scores": scores()}, headers=c.h)


def keys_of(block: str) -> set[str]:
    """The top-level keys of the first `{...}` in block: nested groups are removed first."""
    body = block[block.index("{") + 1:]
    while (flat := re.sub(r"[(\[{][^(){}\[\]]*[)\]}]", "", body)) != body:
        body = flat
    return set(re.findall(r"(?:^|[\s,])([a-z_]+):", body))


def object_block(name: str) -> str:
    """The text of the `object({...})` that starts a `const <name> = ` in queries.ts, by brace counting."""
    i = QUERIES.index(f"const {name} = object({{") + len(f"const {name} = object(")
    depth, j = 0, i
    while True:
        depth += {"{": 1, "}": -1}.get(QUERIES[j], 0)
        j += 1
        if depth == 0:
            return QUERIES[i:j]



def test_list_row_keys_are_exactly_the_parser_keys(env):
    rows = env.sup.get("/api/reviews?state=all").json()["reviews"]
    assert [r["call_id"] for r in rows] == [CALL]
    assert set(rows[0]) == keys_of(object_block("row")) == {"call_id", "caller_label", "line", "ended_at", "verdict", "flags", "review_state", "reviewed_by"}
    assert rows[0]["verdict"] is None and rows[0]["flags"] == [] and rows[0]["review_state"] == "unreviewed" and rows[0]["reviewed_by"] is None


def test_the_label_ends_as_the_call_id_ends(env):
    rows = env.sup.get("/api/reviews?state=all").json()["reviews"]
    assert rows[0]["caller_label"] == env.sup.get(f"/api/reviews/{CALL}").json()["caller_label"] == f"Call {CALL[-8:]}" == "Call 6d7e8f90"


def test_detail_keys_are_exactly_the_parser_keys(env):
    d = env.sup.get(f"/api/reviews/{CALL}").json()
    assert set(d) == keys_of(QUERIES[QUERIES.index("const parseReview"):QUERIES.index("export type Review =")].replace("...saved,", "scorecard: x, scored_by: x, scored_at: x, version: x,"))
    assert [c["item"] for c in d["scorecard"]] == ITEMS and all(c["score"] is None and c["comment"] == "" for c in d["scorecard"])
    assert d["version"] == 0 and d["scored_by"] is None and d["can_score"] is True and d["can_score_reason"] is None
    assert d["quality_verdict"] is None and d["trace_url"] is None
    t = d["transcript"][0]
    assert set(t) == {"at", "who", "text"} and isinstance(t["at"], int) and t["who"] == "caller"
    assert set(d["timings"].values()) <= {0} and d["signals"] == [] and d["actions"] == []


@pytest.mark.parametrize("base", ["http://localhost:3000", "https://traces.example"])
def test_review_links_the_same_trace_as_the_call_page(env, monkeypatch, base):
    monkeypatch.setenv("CONSOLE_TRACE_URL", base)
    got = env.sup.get(f"/api/reviews/{CALL}").json()["trace_url"]
    assert got and got == env.sup.get(f"/api/calls/{CALL}").json()["trace_url"]


def test_review_lists_actions_in_seconds(env):
    env.cs.actions[CALL] = {"items": [{"at": "2026-11-13T16:31:34Z", "action": "freeze_card", "outcome": "done"}], "truncated": False}
    assert env.sup.get(f"/api/reviews/{CALL}").json()["actions"] == [{"tool": "freeze_card", "at": 34, "outcome": "done"}]


def test_review_still_loads_when_actions_fail(env):
    async def boom(id):
        raise CallStateDown("x")
    env.cs.call_actions = boom
    r = env.sup.get(f"/api/reviews/{CALL}")
    assert r.status_code == 200 and r.json()["actions"] == []


def test_saved_keys_are_exactly_the_parser_keys(env):
    saved = put(env.sup).json()
    assert set(saved) == {"scorecard", "scored_by", "scored_at", "version"} == set(re.findall(r"[{ ](\w+)[,:}]", QUERIES.split("const saved = ")[1].split("\n")[0]))
    assert saved["version"] == 1 and saved["scored_by"] == "sam" and saved["scored_at"].endswith("Z")
    assert set(saved["scorecard"][0]) == {"item", "score", "comment"}


def test_the_score_body_keys_queries_sends_match_the_server(env):
    assert "readonly expectedVersion: number" in QUERIES and "readonly score: Result; readonly comment: string" in QUERIES
    assert put(env.sup).status_code == 200



@pytest.mark.parametrize("who", ["sup"])
def test_supervisor_can_read_and_score(env, who):
    c = getattr(env, who)
    assert c.get("/api/reviews").status_code == 200 and c.get(f"/api/reviews/{CALL}").status_code == 200 and put(c).status_code == 200


def test_an_agent_can_do_none_of_it(env):
    c = env.agent
    assert env.admin.get("/api/reviews").status_code == 403 and put(env.admin).status_code == 403
    assert c.get("/api/reviews").status_code == 403 and c.get(f"/api/reviews/{CALL}").status_code == 403 and put(c).status_code == 403
    assert env.sup.get(f"/api/reviews/{CALL}").json()["version"] == 0



def blob(*rs):
    return " ".join(r.text for r in rs)


def test_no_planted_secret_in_any_payload_and_text_is_masked_not_dropped(env):
    comment = f"caller said {SAY}"
    rs = [env.sup.get("/api/reviews?state=all"), env.sup.get(f"/api/reviews/{CALL}"), put(env.sup, body={"expected_version": 0, "scores": scores("no", comment)}),
          env.sup.get(f"/api/reviews/{CALL}")]
    assert all(r.status_code == 200 for r in rs)
    text = blob(*rs)
    assert not [p for p in PLANTED if p in text]
    assert rs[1].json()["transcript"][0]["text"]
    assert rs[3].json()["scorecard"][0]["comment"].startswith("caller said")
    assert not [p for p in PLANTED if p in json.dumps(env.audit.rows)]
    with sqlite3.connect(env.app.state.ctx.users.path) as db:
        kept = db.execute("SELECT scorecard FROM review_scores").fetchone()[0]
    assert not [p for p in PLANTED if p in kept] and "caller said" in kept



@pytest.mark.parametrize("body", [
    {"expected_version": 0, "scores": [{"item": i, "score": "great", "comment": ""} for i in ITEMS]},
    {"expected_version": 0, "scores": [{"item": i, "score": 3, "comment": ""} for i in ITEMS]},
    {"expected_version": 0, "scores": scores()[:4]},
    {"expected_version": 0, "scores": scores()[:4] + [scores()[0]]},
    {"expected_version": 0, "scores": scores()[:4] + [{"item": "rudeness", "score": "yes", "comment": ""}]},
    {"expected_version": 0, "scores": scores("yes", "x" * 501)},
    {"expected_version": -1, "scores": scores()},
    {"expected_version": "0", "scores": scores()},
    {"expected_version": 0, "scores": scores(), "extra": 1},
    {"scores": scores()},
])
def test_a_bad_score_is_422_and_changes_nothing(env, body):
    assert put(env.sup, body=body).status_code == 422
    assert env.sup.get(f"/api/reviews/{CALL}").json()["version"] == 0
    assert not [r for r in env.audit.rows if r["action"] == "reviews.score"]


def test_score_is_stored_with_actor_and_time_and_shows_in_list_and_detail(env):
    assert put(env.sup, body={"expected_version": 0, "scores": scores("partly", "  hesitated  ")}).status_code == 200
    d = env.sup.get(f"/api/reviews/{CALL}").json()
    assert d["scored_by"] == "sam" and d["version"] == 1 and d["scorecard"][0] == {"item": "verification", "score": "partly", "comment": "hesitated"}
    assert env.sup.get("/api/reviews?state=unreviewed").json()["reviews"] == []
    row = env.sup.get("/api/reviews?state=reviewed").json()["reviews"][0]
    assert row["review_state"] == "reviewed" and row["reviewed_by"] == "sam"


def test_a_stale_version_is_409_and_keeps_the_first_score(env):
    assert put(env.sup, version=0).status_code == 200
    r = put(env.sup, version=0, body={"expected_version": 0, "scores": scores("no")})
    assert r.status_code == 409
    d = env.sup.get(f"/api/reviews/{CALL}").json()
    assert d["scored_by"] == "sam" and d["scorecard"][0]["score"] == "yes"
    assert put(env.sup, version=1, body={"expected_version": 1, "scores": scores("no")}).json()["version"] == 2


def test_score_is_audited_attempt_then_success_and_stale_refused(env):
    put(env.sup)
    put(env.sup)
    rows = [(r["actor"], r["outcome"], r["reason"]) for r in env.audit.rows if r["action"] == "reviews.score"]
    assert rows == [(env.sup.staff_id, "attempt", "ok"), (env.sup.staff_id, "success", "ok"), (env.sup.staff_id, "attempt", "ok"), (env.sup.staff_id, "refused", "stale_base")]


def test_opening_a_review_is_audited(env):
    env.sup.get(f"/api/reviews/{CALL}")
    assert [(r["actor"], r["outcome"]) for r in env.audit.rows if r["action"] == "reviews.read"] == [(env.sup.staff_id, "success")]


def test_audit_failure_fails_closed_and_stores_nothing(env):
    env.audit.fail = True
    assert put(env.sup).status_code == 503
    env.audit.fail = False
    assert env.sup.get(f"/api/reviews/{CALL}").json()["version"] == 0


def test_scoring_a_live_or_unknown_or_malformed_call_is_404(env):
    assert put(env.sup, cid=CALL2).status_code == 404
    assert put(env.sup, cid="f" * 32).status_code == 404
    assert put(env.sup, cid="q-1001").status_code == 404
    assert env.sup.get(f"/api/reviews/{CALL2}").status_code == 404 and env.sup.get("/api/reviews/q-1001").status_code == 404


def test_call_state_down_is_503_not_a_cached_answer(env):
    env.cs.down = True
    assert [env.sup.get("/api/reviews").status_code, env.sup.get(f"/api/reviews/{CALL}").status_code, put(env.sup).status_code] == [503, 503, 503]
    assert PLANTED[0] not in env.sup.get("/api/reviews").text


def test_no_call_state_configured_is_503(tmp_path):
    e = Env(tmp_path)
    assert e.sup.get("/api/reviews").status_code == 503


def test_a_bad_state_filter_is_422(env):
    assert env.sup.get("/api/reviews?state=everything").status_code == 422



def test_a_supervisor_who_handled_the_call_cannot_score_it_and_sees_why(env):
    env.cs.calls[CALL]["handled_by"] = ["agent-0002", env.sup.staff_id]
    r = env.sup.get(f"/api/reviews/{CALL}")
    assert "handled_by" not in r.text and f'"{env.sup.staff_id}"' not in r.text
    d = r.json()
    assert (d["can_score"], d["can_score_reason"]) == (False, "own_call")
    r = put(env.sup)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "own_call")
    assert r.json()["error"]["message"] == "You handled this call, so someone else must score it."
    rows = [(x["outcome"], x["reason"]) for x in env.audit.rows if x["action"] == "reviews.score"]
    assert rows == [("refused", "own_call_score")]
    assert env.sup.get(f"/api/reviews/{CALL}").json()["version"] == 0


def test_someone_who_did_not_handle_it_scores_as_before(env):
    env.cs.calls[CALL]["handled_by"] = ["agent-0002"]
    assert put(env.sup).status_code == 200


def test_a_handler_list_in_the_name_form_never_marks_the_scorer_as_a_handler_it_fails_closed(env):
    env.cs.calls[CALL]["handled_by"] = ["sam", "SAM", env.sup.staff_id.upper()]
    r = put(env.sup)
    assert (r.status_code, r.json()["error"]["code"]) == (503, "dependency_down")  # never a silent pass


@pytest.mark.parametrize("bad", [None, "sam", {"sam": 1}, 3])
def test_a_missing_or_malformed_handler_list_fails_closed(env, bad):
    if bad is None:
        del env.cs.calls[CALL]["handled_by"]
    else:
        env.cs.calls[CALL]["handled_by"] = bad
    r = put(env.sup)
    assert (r.status_code, r.json()["error"]["code"]) == (503, "dependency_down")
    assert "own_call_score" not in {x["reason"] for x in env.audit.rows} and env.sup.get(f"/api/reviews/{CALL}").json()["can_score"] is False


def test_an_unknown_call_answers_404_as_before_whatever_the_handlers(env):
    assert put(env.sup, cid="f" * 32).status_code == 404


def test_a_saved_scorecard_is_forwarded_as_closed_answers_without_comments(env):
    assert put(env.sup, body={"expected_version": 0, "scores": scores("partly", "card 4111 1111 1111 1111 hesitated")}).status_code == 200
    [(method, path, who, body, role)] = env.cs.desk_calls
    assert (method, path, who, body) == ("POST", f"/staff/calls/{CALL}/review-scores", "sup-0001", {"scores": {i: "partly" for i in ITEMS}, "revision": 1})
    assert role  # the scorer and role are the headers the desk hop carries, never body fields
    assert "4111" not in json.dumps(body)


@pytest.mark.parametrize("fail", [CallStateDown("x"), NotConfigured("rejected"), Refused(403, "no", "no")])
def test_a_failed_forward_keeps_the_save_and_logs_the_error_type(env, fail, caplog):
    env.cs.desk_fail = fail
    with caplog.at_level("WARNING", logger="synapse.console"):
        assert put(env.sup).status_code == 200
    assert env.sup.get(f"/api/reviews/{CALL}").json()["version"] == 1
    assert type(fail).__name__ in caplog.text and "review_scores_forward_failed" in caplog.text


def test_a_stale_save_forwards_nothing(env):
    assert put(env.sup).status_code == 200
    assert put(env.sup, version=0).status_code == 409
    assert len(env.cs.desk_calls) == 1


def test_a_rescore_forwards_the_next_revision(env):
    assert put(env.sup).status_code == 200
    assert put(env.sup, version=1).status_code == 200
    assert [c[3]["revision"] for c in env.cs.desk_calls] == [1, 2]
