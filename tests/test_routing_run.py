"""The offline routing runner: a scripted fake SDK stands in for the model, so no network and no key are used."""
import json
import socket

import pytest

from synapse import usage
from synapse.evals import routing_run
from synapse.evals.client import ClaudeClient
from synapse.studio.seed import SEED_ROOT
from tests.fake_claude import FakeSDK, status_error, text_reply, tool_reply

PRICE = usage.ModelPrice(input=1.0, cache_read=0.1, cache_write=1.25, output=5.0)  # per million tokens


def route(team, inp=100, out=20):
    return tool_reply("transfer", {"target": team, "reason": "caller_need"}, inp, out)


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("the routing runner opened a socket")
    monkeypatch.setattr(socket.socket, "connect", refuse)


def run(monkeypatch, replies, *argv):
    """(exit code, printed text, the fake SDK) of one run on scripted replies."""
    sdk = FakeSDK(replies)
    made = []

    def make_client(budget):
        c = ClaudeClient(budget, sdk)
        monkeypatch.setitem(usage._CONFIGURED, c.model, PRICE)
        made.append(c)
        return c
    return routing_run.main(list(argv), make_client=make_client), sdk


def test_one_line_per_case_with_pass_fail_and_a_summary(monkeypatch, capsys, no_network):
    # cases 31-35 expect general_help, products_loans, products_loans(33), general_help(34), lost_card(35)
    replies = [route("general_help"), route("products_loans"), route("general_help"), text_reply("Sure."), api_down()]
    code, sdk = run(monkeypatch, replies, "--cases", "31-35")
    out = capsys.readouterr().out
    rows = [l for l in out.splitlines() if l.startswith(("31-", "32-", "33-", "34-", "35-"))]
    assert len(rows) == 5 and len(sdk.calls) == 5
    assert "PASS" in rows[0] and "PASS" in rows[1] and "FAIL" in rows[2]
    assert "none" in rows[3] and "FAIL" in rows[3]  # no transfer: counted, not a crash
    assert "ERROR" in rows[4]                      # an outage: counted, not a crash
    assert "pass 2 fail 1 no_route 1 error 1" in out
    assert code == 1


def api_down():
    return status_error(500)


def test_the_request_is_the_real_front_door_prompt_and_tools(monkeypatch, capsys, no_network):
    _, sdk = run(monkeypatch, [route("lost_card")], "--cases", "1")
    sent = sdk.calls[0]
    assert "You answer the phone for Synapse" in sent["system"]
    assert {t["name"] for t in sent["tools"]} >= {"transfer", "end_call"}
    assert "temperature" not in sent  # the agent sends none to this model


def test_an_ad_hoc_utterance_with_and_without_an_expected_team(monkeypatch, capsys, no_network):
    code, sdk = run(monkeypatch, [route("general_help"), route("products_loans")],
                    "--utterance", "what was the cash machine fee abroad back in 2025::general_help",
                    "--utterance", "how much is a foreign cash withdrawal")
    out = capsys.readouterr().out
    assert "u1" in out and "u2" in out and "PASS" in out and "n/a" in out
    assert code == 0 and sdk.calls[0]["messages"][-1]["content"].startswith("what was the cash machine")


def test_a_baseline_prompt_gives_a_flip_table(monkeypatch, capsys, tmp_path, no_network):
    body = json.loads((SEED_ROOT / "agent" / "front_door.json").read_text())
    body["prompt"]["role"] = "OLD ROLE. " + body["prompt"]["role"]
    base = tmp_path / "old.json"
    base.write_text(json.dumps(body))
    # baseline first (case 31 wrong), then current (right); case 32 right in both
    replies = [route("lost_card"), route("products_loans"), route("general_help"), route("products_loans")]
    out_json = tmp_path / "r.json"
    code, sdk = run(monkeypatch, replies, "--cases", "31-32", "--baseline-prompt", str(base), "--out", str(out_json))
    out = capsys.readouterr().out
    assert "OLD ROLE." in sdk.calls[0]["system"] and "OLD ROLE." not in sdk.calls[2]["system"]
    flips = out.split("flips", 1)[1]
    assert "31-general_help" in flips and "FIXED" in flips and "32-products_loans" not in flips
    data = json.loads(out_json.read_text())
    assert data["summary"]["current"]["pass"] == 2 and data["flips"][0]["id"] == "31-general_help"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["old.json", "r.json"]


def test_over_the_case_cap_refuses_before_any_call(monkeypatch, capsys, no_network):
    code, sdk = run(monkeypatch, [], "--case-cap", "3", "--cases", "1-5")
    assert code == 2 and sdk.calls == [] and "case cap" in capsys.readouterr().err


def test_the_cost_cap_stops_the_run_and_counts_the_rest_skipped(monkeypatch, capsys, no_network):
    # each reply costs 1,000,000 input tokens at 1 USD per million: 1 USD
    replies = [route("lost_card", inp=1_000_000, out=0)] * 5
    code, sdk = run(monkeypatch, replies, "--cases", "1-5", "--max-cost", "2.5")
    out = capsys.readouterr().out
    assert len(sdk.calls) == 3 and "skipped 2" in out


def test_an_unpriced_model_is_refused_when_a_cost_cap_is_set(monkeypatch, capsys, no_network):
    monkeypatch.setattr(usage, "_CONFIGURED", {})
    monkeypatch.setattr(usage, "PRICES", {})
    sdk = FakeSDK([])
    code = routing_run.main(["--cases", "1"], make_client=lambda b: ClaudeClient(b, sdk))
    assert code == 2 and sdk.calls == []


def test_a_baseline_that_does_not_load_is_refused_before_any_call(monkeypatch, capsys, tmp_path, no_network):
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    code, sdk = run(monkeypatch, [], "--cases", "1", "--baseline-prompt", str(bad))
    assert code == 2 and sdk.calls == []
