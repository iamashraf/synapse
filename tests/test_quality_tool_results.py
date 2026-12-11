"""The quality observer judges a reply against the tool results of its turn. The worker decides what may leave (shown_result:
a data_class public tool's result, masked; any other tool, the literal "withheld" beside its name). Call-state keeps that
fact with the quality check, masked like transcript text, and the console's Explain shows it with the verdict and reason."""
import asyncio

import pytest

from synapse.control.service import jobs_from_events
from synapse.tracing import set_public_connector_tools
from synapse.workers.common import shown_result
from test_callstate_staff_wiring import H, build, new, peer_client, w


@pytest.fixture(autouse=True)
def no_connectors():
    set_public_connector_tools(())
    yield
    set_public_connector_tools(())


# the worker decides, in the process that offered the tools

def test_a_public_builtin_tool_result_is_kept_and_masked():
    assert shown_result("search_knowledge", "Branches open 9am to 5pm. Card 4111111111111111") .startswith("Branches open 9am to 5pm")
    assert "4111111111111111" not in shown_result("search_knowledge", "Card 4111111111111111")


@pytest.mark.parametrize("name", ["check_balance", "verify_caller", "transfer", "delivery_track", "crm_lookup", "", "Search_Knowledge"])
def test_customer_data_unknown_and_studio_built_tools_are_withheld(name):
    assert shown_result(name, "balance 1200") == "withheld"


def test_a_connector_tool_is_public_only_while_offered_as_public_in_this_process():
    assert shown_result("crm_hours", "open late on Thursdays") == "withheld"
    set_public_connector_tools(["crm_hours"])
    assert shown_result("crm_hours", "open late on Thursdays") == "open late on Thursdays"
    assert shown_result("crm_customer", "open late on Thursdays") == "withheld"


# call-state: the fact rides the feed line and is stored with the check

@pytest.fixture
def world(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    return app, c, call


TOOLS = [{"name": "search_knowledge", "s": 0.4, "result": "Branches open 9am to 5pm. Card 4111111111111111"},
         {"name": "check_balance", "s": 0.2, "result": "withheld"}]


def say(c, call, seq=1, tools=TOOLS):
    r = c.post(f"/calls/{call['call_id']}/transcript", headers=w(call),
               json={"who": "agent", "text": "We open at 9am.", "seq": seq, "timings": {"tools": tools}})
    assert r.status_code == 204, r.text


def test_the_feed_line_carries_each_tool_name_and_its_shown_result(world):
    app, c, call = world
    say(c, call)
    [d] = [e["data"] for e in app.state.store.events_after(0)[0] if e["kind"] == "call.transcript"]
    assert [t["name"] for t in d["tools"]] == ["search_knowledge", "check_balance"]
    assert d["tools"][0]["result"].startswith("Branches open 9am to 5pm") and "4111111111111111" not in d["tools"][0]["result"]
    assert d["tools"][1]["result"] == "withheld"


def test_a_line_with_no_tool_result_carries_no_tools(world):
    app, c, call = world
    say(c, call, tools=[{"name": "check_balance", "s": 0.2}])
    [d] = [e["data"] for e in app.state.store.events_after(0)[0] if e["kind"] == "call.transcript"]
    assert "tools" not in d


def test_the_quality_check_keeps_the_lines_tool_results_and_explain_reads_them(world):
    app, c, call = world
    cid = call["call_id"]
    say(c, call, seq=1)
    obs = peer_client(app, "observer")
    assert obs.post(f"/calls/{cid}/signals", json={"turn": 1, "name": "quality", "value": "ok", "reason": "matches the hours"}).status_code == 200
    assert obs.post(f"/calls/{cid}/signals", json={"turn": 1, "name": "sentiment", "value": "calm"}).status_code == 200
    [d] = [e["data"] for e in app.state.store.events_after(0)[0] if e["kind"] == "call.signal" and e["data"]["name"] == "quality"]
    assert [(t["name"], t["result"][:22]) for t in d["tools"]] == [("search_knowledge", "Branches open 9am to 5"), ("check_balance", "withheld")]
    got = peer_client(app, "console").get(f"/staff/calls/{cid}/explain", headers=H).json()["observers"]["quality"]
    assert got == [{"turn": 1, "value": "ok", "reason": "matches the hours", "tools": d["tools"]}]


def test_a_quality_check_on_a_line_with_no_tools_stores_none_and_only_the_newest_check_per_line_is_read(world):
    app, c, call = world
    cid = call["call_id"]
    say(c, call, seq=1, tools=[])
    obs = peer_client(app, "observer")
    obs.post(f"/calls/{cid}/signals", json={"turn": 1, "name": "quality", "value": "weak", "reason": "first"})
    obs.post(f"/calls/{cid}/signals", json={"turn": 1, "name": "quality", "value": "ok", "reason": "second"})
    got = peer_client(app, "console").get(f"/staff/calls/{cid}/explain", headers=H).json()["observers"]["quality"]
    assert got == [{"turn": 1, "value": "ok", "reason": "second", "tools": []}]


def test_the_observer_cannot_send_tool_results_of_its_own(world):
    app, _, call = world
    r = peer_client(app, "observer").post(f"/calls/{call['call_id']}/signals", json={
        "turn": 1, "name": "quality", "value": "ok", "tools": [{"name": "check_balance", "result": "balance 1200"}]})
    assert r.status_code == 422


# the observer: the judge reads each result with its tool's name

def test_an_agent_line_becomes_a_job_with_its_tool_results_named():
    ev = [{"id": "c", "kind": "call.transcript", "data": {"who": "agent", "text": "We open at 9am.", "seq": 3, "final": True,
                                                         "tools": [{"name": "search_knowledge", "result": "Open 9am to 5pm"},
                                                                   {"name": "check_balance", "result": "withheld"}]}}]
    [j] = jobs_from_events(ev)
    assert j.untrusted == ["search_knowledge: Open 9am to 5pm", "check_balance: withheld"]


def test_the_quality_model_gets_each_result_quoted_as_a_tool_result():
    from synapse.control.observers import run_quality
    seen = {}

    class M:
        def system(self, name):
            return "sys"

        async def ask(self, observer, system, user, schema, timeout):
            seen["user"] = user
    asyncio.run(run_quality(M(), "We open at 9am.", ["search_knowledge: Open 9am to 5pm", "check_balance: withheld"], 1.0))
    assert seen["user"].count('source="tool_result"') == 2 and "check_balance: withheld" in seen["user"]


# the console: the fact beside the verdict and reason, per reply

def test_explain_puts_the_quality_check_with_its_tool_results_on_its_reply():
    from synapse.console.explain_api import assemble
    call = {"state": "live", "transcript": [{"seq": 1, "who": "agent", "text": "We open at 9am.", "at": "2026-12-08T10:00:00Z"}]}
    found = {"items": [], "observers": {"coverage": [{"observer": "quality", "turn": 1, "status": "ok"}], "review": None,
                                        "quality": [{"turn": 1, "value": "ok", "reason": "matches the hours",
                                                     "tools": [{"name": "search_knowledge", "result": "Open 9am to 5pm"},
                                                               {"name": "check_balance", "result": "withheld"}]}]}}
    out = assemble("c" * 32, {"call": call, "decisions": found, "worker": {"state": "ok", "items": [], "engine": None}, "cost": None})
    [t] = [t for t in out["turns"] if t["seq"] == 1]
    assert t["quality"] == {"value": "ok", "reason": "matches the hours",
                            "tools": [{"name": "search_knowledge", "public": [], "result": "Open 9am to 5pm"}, {"name": "check_balance", "public": [], "result": "withheld"}]}


def test_explain_without_a_quality_check_says_none():
    from synapse.console.explain_api import assemble
    call = {"state": "live", "transcript": [{"seq": 1, "who": "agent", "text": "Hello.", "at": "2026-12-08T10:00:00Z"}]}
    out = assemble("c" * 32, {"call": call, "decisions": {"items": []}, "worker": {"state": "ok", "items": [], "engine": None}, "cost": None})
    assert out["turns"][0]["quality"] is None
