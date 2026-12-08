import re
import logging
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from synapse.callstate.ctx import Ctx
from synapse.callstate.staff import router

STAFF = "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"
WORKER, KEYPAD = "wOrKerTok3nQ9xLpV7sWd4Yc8Zr1Ab", "kEyPadTok3nQ9xLpV7sWd4Yc8Zr1Ab"
PIN, CARD = "4821", "4111111111111111"
PLANTED = (STAFF, WORKER, KEYPAD, PIN, CARD, "cust-777", "call-room-secret", "FACT-SECRET", "hash-deadbeef")
T0 = 1_794_000_000.0  # 2026-11-06T...Z


def mkcall(cid, ended=False, flow=True, trace_id="a" * 32, n=0):
    trace = [{"step": "s0", "event": "start", "at": int(T0) + n}, {"step": "s0", "event": "spoken", "at": int(T0) + n + 1},
             {"step": "s1", "event": "next", "at": int(T0) + n + 2}]
    return {"id": cid, "state": "ended" if ended else "verified", "created_at": T0 + n, "room": "call-room-secret",
            "customer_id": "cust-777", "worker_token": WORKER, "keypad_token": KEYPAD, "worker_hash": "hash-deadbeef",
            "record": SimpleNamespace(tier="strong_verified", active="billing", facts={"k": "FACT-SECRET"}),
            "flow": {"line": "main", "name": "greet", "version": 3, "trace": trace} if flow else None,
            "trace_id": trace_id, "ended_reason": "hangup" if ended else None,
            "transcript": [{"seq": 0, "at": "2026-11-06T00:00:00Z", "who": "caller", "text": f"pin {PIN} card {CARD}"},
                           {"seq": 1, "at": "2026-11-06T00:00:01Z", "who": "agent", "text": f"token {STAFF}"}]}


def build(tmp_path, calls, token=STAFF, mode=0o600, monkeypatch=None, wall=None, call_actions="stub", call_owner=None,
          call_refusals="stub", refusals="stub", call_explain="stub", call_health=None):
    if call_actions == "stub":
        call_actions = lambda cid: {"items": [{"at": "2026-11-06T00:00:00Z", "action": "freeze_card", "outcome": "done"}], "truncated": False}
    if call_refusals == "stub":
        call_refusals = lambda cid: {"items": [{"at": "2026-11-06T00:00:00Z", "action": "otp_verify", "outcome": "refused"}], "truncated": False}
    if refusals == "stub":
        refusals = lambda n: {"items": [{"at": "2026-11-06T00:00:00Z", "call_ref": "0123ab", "action": "handoff", "outcome": "refused"}][:n]}
    if call_explain == "stub":
        call_explain = lambda cid: {"items": [{"at": "2026-11-06T00:00:00Z", "action": "otp_verify", "outcome": "refused", "reason": "code wrong"}], "truncated": False}
    audits = []
    if token is not None:
        f = tmp_path / "staff"
        f.write_text(token + "\n")
        os.chmod(f, mode)
        monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    else:
        monkeypatch.setenv("STAFF_TOKEN_FILE", str(tmp_path / "missing"))
    by_id = {c["id"]: c for c in calls}

    def fresh(cid):
        from fastapi import HTTPException
        if cid not in by_id:
            raise HTTPException(404)
        return by_id[cid]

    def flow_view(c):
        return {"step": "s1", "type": "agent" if c["id"] != "c-menu" else "menu", "deadline_in": 12.5} if c["flow"] else None

    ctx = Ctx(store=None, mutate=None, worker_call=None, fresh=fresh, fresh_all=lambda: list(by_id.values()),
              flow_view=flow_view, audit=lambda *a: audits.append(a), wall=wall or (lambda: T0),
              gate=None, check_caller=None, call_actions=call_actions, call_owner=call_owner,
              call_refusals=call_refusals, refusals=refusals, call_explain=call_explain, call_health=call_health)
    app = FastAPI()
    app.include_router(router(ctx))
    return TestClient(app), audits


ROUTES = ["/staff/calls", "/staff/calls/c1", "/staff/calls/c1/actions", "/staff/calls/c1/refusals", "/staff/calls/c1/explain", "/staff/refusals", "/staff/prompts/usage", "/staff/health/calls"]
CALLS = lambda: [mkcall("c1"), mkcall("c2", ended=True, n=10), mkcall("c3", ended=True, n=20), mkcall("c-menu", n=5, trace_id=None)]


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("hdr", [None, "", "wrong", WORKER, KEYPAD, "Bearer " + STAFF, STAFF[:-1]])
def test_bad_token_403(tmp_path, monkeypatch, caplog, path, hdr):
    c, audits = build(tmp_path, CALLS(), monkeypatch=monkeypatch)
    r = c.get(path, headers={} if hdr is None else {"X-Staff-Token": hdr})
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}
    assert audits == [(None, "staff", "refused", "forbidden")]
    assert STAFF not in r.text and STAFF not in repr(audits)


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("tok", [None, "short"])
def test_unavailable_503(tmp_path, monkeypatch, path, tok):
    c, _ = build(tmp_path, CALLS(), token=tok, monkeypatch=monkeypatch)
    r = c.get(path, headers={"X-Staff-Token": STAFF})
    assert r.status_code == 503 and r.json() == {"detail": "staff access unavailable"}


def test_loose_mode_503(tmp_path, monkeypatch):
    c, _ = build(tmp_path, CALLS(), mode=0o644, monkeypatch=monkeypatch)
    assert c.get("/staff/calls", headers={"X-Staff-Token": STAFF}).status_code == 503


def ok(tmp_path, monkeypatch, calls=None):
    c, audits = build(tmp_path, calls or CALLS(), monkeypatch=monkeypatch)
    c.headers["X-Staff-Token"] = STAFF
    return c, audits


def test_actions_route_shape(tmp_path, monkeypatch):
    c, audits = ok(tmp_path, monkeypatch)
    r = c.get("/staff/calls/c1/actions")
    assert r.status_code == 200 and r.json()["items"][0]["action"] == "freeze_card" and r.json()["truncated"] is False
    assert audits == []


def test_actions_unknown_call_404(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch)
    assert c.get("/staff/calls/nope/actions").status_code == 404


def test_actions_without_reader_503(tmp_path, monkeypatch):
    c, _ = build(tmp_path, CALLS(), monkeypatch=monkeypatch, call_actions=None)
    assert c.get("/staff/calls/c1/actions", headers={"X-Staff-Token": STAFF}).status_code == 503


def test_call_refusals_route_shape(tmp_path, monkeypatch):
    seen = []
    c, audits = build(tmp_path, CALLS(), monkeypatch=monkeypatch,
                      call_refusals=lambda cid: seen.append(cid) or {"items": [], "truncated": False})
    r = c.get("/staff/calls/c1/refusals", headers={"X-Staff-Token": STAFF})
    assert r.status_code == 200 and r.json() == {"items": [], "truncated": False} and seen == ["c1"]
    c, _ = ok(tmp_path, monkeypatch)
    assert c.get("/staff/calls/c1/refusals").json()["items"][0]["action"] == "otp_verify"
    r = c.get("/staff/refusals?limit=1")
    assert r.status_code == 200 and r.json()["items"][0]["call_ref"] == "0123ab"
    assert audits == []


def test_call_explain_route(tmp_path, monkeypatch):
    seen = []
    c, audits = build(tmp_path, CALLS(), monkeypatch=monkeypatch,
                      call_explain=lambda cid: seen.append(cid) or {"items": [], "truncated": False})
    c.headers["X-Staff-Token"] = STAFF
    assert c.get("/staff/calls/c1/explain").json() == {"items": [], "truncated": False, "reviews": []} and seen == ["c1"]
    assert c.get("/staff/calls/nope/explain").status_code == 404 and seen == ["c1"]
    c, _ = build(tmp_path, CALLS(), monkeypatch=monkeypatch, call_explain=None)
    assert c.get("/staff/calls/c1/explain", headers={"X-Staff-Token": STAFF}).status_code == 503
    assert audits == []


def test_health_calls_route(tmp_path, monkeypatch):
    c, audits = build(tmp_path, CALLS(), monkeypatch=monkeypatch, call_health=lambda: {"items": []})
    assert c.get("/staff/health/calls", headers={"X-Staff-Token": STAFF}).json() == {"items": []}
    c, _ = build(tmp_path, CALLS(), monkeypatch=monkeypatch)
    assert c.get("/staff/health/calls", headers={"X-Staff-Token": STAFF}).status_code == 503
    assert audits == []


def test_detail_serves_the_grounding_of_agent_lines_masked(tmp_path, monkeypatch):
    call = mkcall("c1")
    call["transcript"][1]["grounding"] = {"status": "refused_below_floor", "gate_score": 0.2,
                                          "sources": [{"passage_id": "p", "document": f"doc {PIN}", "heading_path": "h"}]}
    c, _ = ok(tmp_path, monkeypatch, calls=[call])
    g = c.get("/staff/calls/c1").json()["grounding"]
    assert [x["seq"] for x in g] == [1] and g[0]["status"] == "refused_below_floor" and PIN not in str(g)


def test_refusals_limit_default_and_bounds(tmp_path, monkeypatch):
    seen = []
    c, _ = build(tmp_path, CALLS(), monkeypatch=monkeypatch, refusals=lambda n: seen.append(n) or {"items": []})
    c.headers["X-Staff-Token"] = STAFF
    assert [c.get(q).status_code for q in ("/staff/refusals", "/staff/refusals?limit=1", "/staff/refusals?limit=500")] == [200] * 3
    assert seen == [100, 1, 500]


def test_call_refusals_unknown_call_404(tmp_path, monkeypatch):
    seen = []
    c, _ = build(tmp_path, CALLS(), monkeypatch=monkeypatch, call_refusals=lambda cid: seen.append(cid))
    assert c.get("/staff/calls/nope/refusals", headers={"X-Staff-Token": STAFF}).status_code == 404 and seen == []


def test_refusals_limit_bounds_422(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch)
    for bad in ("?limit=0", "?limit=501", "?limit=x"):
        assert c.get("/staff/refusals" + bad).status_code == 422


def test_refusals_without_reader_503(tmp_path, monkeypatch):
    c, _ = build(tmp_path, CALLS(), monkeypatch=monkeypatch, call_refusals=None, refusals=None)
    c.headers["X-Staff-Token"] = STAFF
    for path in ("/staff/calls/c1/refusals", "/staff/refusals"):
        r = c.get(path)
        assert r.status_code == 503 and r.json() == {"detail": "not available"}
    assert c.get("/staff/calls/nope/refusals").status_code == 404  # an unknown call is still 404 first


def test_list_filters_and_order(tmp_path, monkeypatch):
    c, audits = ok(tmp_path, monkeypatch)
    ids = lambda q: [i["id"] for i in c.get("/staff/calls" + q).json()["items"]]
    assert sorted(ids("")) == ["c-menu", "c1"] and sorted(ids("?state=live")) == ["c-menu", "c1"]
    assert ids("?state=ended") == ["c3", "c2"]
    assert sorted(ids("?state=all")) == ["c-menu", "c1", "c2", "c3"]
    assert ids("?state=ended&limit=1") == ["c3"]
    for bad in ("?limit=0", "?limit=51", "?state=bogus"):
        assert c.get("/staff/calls" + bad).status_code == 422
    assert audits == []


def test_a_studio_pinned_call_says_its_graph_comes_from_the_studio(tmp_path, monkeypatch):
    call = mkcall("c1")
    call["flow"]["studio"] = {"seq": 1, "version_sha": "b" * 64, "binding_version": "v001"}
    c, _ = ok(tmp_path, monkeypatch, [call])
    assert c.get("/staff/calls/c1").json()["graph_ref"] == {"flow": "greet", "version": 3, "source": "studio"}


def test_a_flows_file_that_pins_studio_agents_is_still_read_from_flows(tmp_path, monkeypatch):
    call = mkcall("c1")
    call["flow"]["studio"] = {"agents": {"helper": {"version": "v001"}}}
    c, _ = ok(tmp_path, monkeypatch, [call])
    assert c.get("/staff/calls/c1").json()["graph_ref"]["source"] == "flows"


def test_list_limit_50(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch, [mkcall(f"x{i}", n=i) for i in range(60)])
    assert len(c.get("/staff/calls").json()["items"]) == 50


def test_item_shape_and_traceability(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch)
    item = c.get("/staff/calls/c1").json()
    assert item["id"] == "c1" and item["line"] == "main" and item["flow"] == "greet" and item["version"] == 3
    assert (item["step"], item["step_type"], item["agent"], item["tier"], item["state"]) == ("s1", "agent", "billing", "strong_verified", "live")
    assert item["started_at"] == "2026-11-06T09:20:00Z" or item["started_at"].endswith("Z")
    assert item["step_entered_at"].endswith("Z") and item["trace_id"] == "a" * 32
    assert [p["event"] for p in item["path"]] == ["start", "next"] and item["graph_ref"] == {"flow": "greet", "version": 3, "source": "flows"}
    assert item["deadline_in"] == 12.5 and item["ended_reason"] is None
    assert [t["who"] for t in item["transcript"]] == ["caller", "agent"] and set(item["transcript"][0]) == {"seq", "at", "who", "text", "truncated", "final"}
    for i in c.get("/staff/calls?state=all").json()["items"]:
        assert c.get(f"/staff/calls/{i['id']}").json()["id"] == i["id"]


def test_detail_names_the_owner_only_when_the_ctx_knows_one(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch)
    assert c.get("/staff/calls/c1").json()["owner"] is None  # no escalation engine: nobody owns it
    c, _ = build(tmp_path, [mkcall("c1")], monkeypatch=monkeypatch, call_owner=lambda cid: "ann")
    assert c.get("/staff/calls/c1", headers={"X-Staff-Token": STAFF}).json()["owner"] == "ann"


def test_menu_has_no_agent_and_untraced_key_present(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch)
    item = c.get("/staff/calls/c-menu").json()
    assert item["agent"] is None and "trace_id" in item and item["trace_id"] is None


def test_no_flow_call(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch, [mkcall("n1", flow=False)])
    item = c.get("/staff/calls/n1").json()
    for k in ("line", "flow", "version", "step", "step_type", "step_entered_at", "graph_ref", "deadline_in"):
        assert item[k] is None
    assert item["path"] == []


def test_ended_reason_and_404(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch)
    assert c.get("/staff/calls/c2").json()["ended_reason"] == "hangup"
    a, b = c.get("/staff/calls/nope"), c.get("/nothing-here")
    assert a.status_code == 404 and a.json() == b.json()


def test_nothing_planted_leaks(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    c, audits = ok(tmp_path, monkeypatch)
    texts = [c.get(p).text for p in ("/staff/calls?state=all", "/staff/calls/c1", "/staff/calls/c2", "/staff/calls/c-menu")]
    blob = "\n".join(texts) + repr(audits) + caplog.text
    for p in PLANTED:
        assert p not in blob, p


def test_ended_list_sorts_on_ended_at_first(tmp_path, monkeypatch):
    a, b = mkcall("ea", ended=True, n=20), mkcall("eb", ended=True, n=10)
    a["ended_at"], b["ended_at"] = T0 + 100, T0 + 200  # eb ended last although ea's trace is newer
    c, _ = ok(tmp_path, monkeypatch, calls=[a, b])
    assert [i["id"] for i in c.get("/staff/calls?state=ended").json()["items"]] == ["eb", "ea"]
    assert "ended_at" not in c.get("/staff/calls?state=ended").json()["items"][0]


def test_call_tokens_in_a_transcript_line_are_masked(tmp_path, monkeypatch):
    call = mkcall("c1")
    call["transcript"] = [{"seq": 0, "at": "2026-11-06T00:00:00Z", "who": "agent", "text": f"w {WORKER} k {KEYPAD}"}]
    c, _ = ok(tmp_path, monkeypatch, calls=[call])
    body = c.get("/staff/calls/c1").text
    assert WORKER not in body and KEYPAD not in body


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("sent", [STAFF + "x", STAFF[:-1], STAFF[: len(STAFF) // 2]])
def test_staff_token_must_match_exactly(tmp_path, monkeypatch, path, sent):
    c, audits = ok(tmp_path, monkeypatch)
    c.headers["X-Staff-Token"] = sent
    r = c.get(path)
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}
    assert sent not in r.text and len(audits) == 1


def test_refusal_audit_is_folded_per_window(tmp_path, monkeypatch):
    now = [T0]
    c, audits = build(tmp_path, CALLS(), monkeypatch=monkeypatch, wall=lambda: now[0])
    for _ in range(6):
        assert c.get("/staff/calls").status_code == 403
    assert len(audits) == 1
    now[0] += 61
    assert c.get("/staff/calls").status_code == 403
    assert len(audits) == 2


def test_live_and_all_lists_are_newest_first(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch)
    ids = lambda q: [i["id"] for i in c.get("/staff/calls" + q).json()["items"]]
    assert ids("?state=live") == ["c-menu", "c1"]
    assert ids("?state=all") == ["c3", "c2", "c-menu", "c1"]  # by start time, newest first


def test_masking_uses_the_token_the_check_was_built_with(tmp_path, monkeypatch):
    c, _ = ok(tmp_path, monkeypatch)  # the router is built here, with STAFF
    f = tmp_path / "staff"
    f.write_text("rotatedT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE\n")
    os.chmod(f, 0o600)
    assert STAFF not in c.get("/staff/calls/c1").text  # the token that still opens the door stays masked


def test_unusable_token_file_is_logged_once_with_the_reason_not_the_content(tmp_path, monkeypatch, caplog):
    with caplog.at_level(logging.WARNING):
        c, _ = build(tmp_path, CALLS(), token="short-secret-value", monkeypatch=monkeypatch)
    assert c.get("/staff/calls").status_code == 503
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "STAFF_TOKEN_FILE" in text and "short-secret-value" not in text


FORMS = ["card 4111.1111.1111.1111", "card 4111  1111  1111  1111", "card4111111111111111 ok", "card 4111111111111111111",
         "my pin is 4 8 2 1", "pin 48 21", "4821", "4821.", "your card ending 1111", "my pin is 4, 8, 2, 1.", "pin: 48 21",
         "card 4111, 1111, 1111, 1111", "my PIN is forty-eight twenty-one", "my pin is one two three four",
         "my pin is 4\u20138\u20132\u20131", "my pin is 4\u20148\u20142\u20141", "my pin is 4\u20118\u20112\u20111",
         "my pin is 4\u22128\u22122\u22121", "card 4111\u00a01111\u00a01111\u00a01111", "card 4111\u20091111\u20091111\u20091111",
         "card 4111\u20131111\u20131111\u20131111"]


@pytest.mark.parametrize("form", FORMS)
def test_detail_masks_the_reviewers_forms_on_both_sides(tmp_path, monkeypatch, form):
    call = mkcall("c1")
    call["transcript"] = [{"seq": 0, "at": "2026-11-06T00:00:00Z", "who": "caller", "text": form},
                          {"seq": 1, "at": "2026-11-06T00:00:01Z", "who": "agent", "text": form}]
    c, _ = ok(tmp_path, monkeypatch, calls=[call])
    got = c.get("/staff/calls/c1").json()["transcript"]
    assert len(got) == 2
    for line in got:
        text = line["text"]
        assert not re.search(r"\d{4}", text) and not re.search(r"\d\D{0,3}\d\D{0,3}\d\D{0,3}\d", text), "digits left in a line"
        assert not re.search(r"\b(one|two|three|four|forty|eight|twenty)\b", text.lower()), "spoken digits left in a line"
