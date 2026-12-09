"""The ten demo lines (owner Q1): each fictional dial number reaches its own flow through the real call-state dispatch.
Offline: a fake dispatcher, no LLM, no network. The mutants below prove the check is not vacuous."""
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from flow_registry_fixtures import head_flows

from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter

REPO_FLOWS = head_flows()  # the committed data at HEAD, not the working copy
ORIGIN = "http://127.0.0.1:8800"
# line -> (dial number, flow, version, entry step). The only alias is loans -> product_line (same specialist).
EXPECT = {
    "main": ("+15550100001", "main_line", "v005", "front"),
    "person": ("+15550100002", "person_line", "v001", "front"),
    "lost_card": ("+15550100003", "lost_card_line", "v005", "front"),
    "product": ("+15550100004", "product_line", "v002", "front"),
    "chat_to_call": ("+15550100005", "chat_to_call_line", "v002", "front"),
    "balance": ("+15550100006", "account_line", "v002", "front"),
    "dispute": ("+15550100007", "dispute_line", "v001", "front"),
    "replace_card": ("+15550100008", "replace_card_line", "v002", "front"),
    "loans": ("+15550100009", "product_line", "v002", "front"),
    "general": ("+15550100010", "general_line", "v002", "front"),
    "reviewed_order": ("+15550100011", "reviewed_order_line", "v001", "front"),  # the two people-in-the-loop demo lines
    "upset_caller": ("+15550100012", "main_line", "v005", "front"),
}


class _Disp:
    def dispatch(self, agent_name, room, metadata):
        pass


def dispatch_all(root: Path, tmp: Path) -> dict:
    """POST /calls once per dial number and once per line key. Returns {line: (by_number, by_key)}, each
    (line, flow, version, step) or the HTTP status when refused."""
    app = create_app(dispatcher=_Disp(), audit_path=str(tmp / "audit.jsonl"), flows_root=root,
                     limiter=InMemoryCallLimiter(1000, 60.0, 1000, 1800.0, 100, 1000, 600.0))
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})

    def one(body):
        r = c.post("/calls", json=body)
        if r.status_code != 200:
            return r.status_code
        f = app.state.calls[r.json()["call_id"]]["flow"]
        return f["line"], f["name"], f["version"], f["pos"]["step"]

    return {k: (one({"to_number": v[0]}), one({"line": k})) for k, v in EXPECT.items()}


def check(root: Path, tmp: Path) -> None:
    got = dispatch_all(root, tmp)
    for line, (_, flow, version, step) in EXPECT.items():
        assert got[line] == ((line, flow, version, step),) * 2, (line, got[line])
    assert len({v[0] for v in EXPECT.values()}) == len(EXPECT)  # no two lines share a number
    assert len({(v[1], v[2]) for v in EXPECT.values()}) >= 9  # distinct flows; only loans aliases product
    ep = json.loads((root / "entrypoints.json").read_text())["lines"]
    assert {k: v["number"] for k, v in ep.items()} == {k: v[0] for k, v in EXPECT.items()}  # nothing extra bound


def test_ten_lines_dispatch_to_their_own_flow_by_number_and_by_key(tmp_path):
    check(REPO_FLOWS, tmp_path)


def test_numbers_are_in_the_fictional_555_01xx_block():
    assert all(v[0].startswith("+1555010") for v in EXPECT.values())


@pytest.fixture
def copy(tmp_path):
    shutil.copytree(REPO_FLOWS, tmp_path / "flows")
    return tmp_path / "flows"


def _edit(root, name, fn):
    p = root / name
    d = json.loads(p.read_text())
    fn(d)
    p.write_text(json.dumps(d, indent=2) + "\n")


def _swap_numbers(d):
    a, b = d["lines"]["balance"], d["lines"]["dispute"]
    a["number"], b["number"] = b["number"], a["number"]


def _alias_dispute_to_main(d):
    d["lines"]["dispute"].update(flow="main_line", version="v004")


def _unpublish_dispute_flow(d):
    d["flows"]["dispute_line"]["versions"]["v001"]["state"] = "rejected"


@pytest.mark.parametrize("name,fn", [("entrypoints.json", _swap_numbers), ("entrypoints.json", _alias_dispute_to_main),
                                     ("registry.json", _unpublish_dispute_flow)],
                         ids=["swap_two_numbers", "alias_a_line_wrongly", "unpublish_a_flow"])
def test_mutants_make_the_check_fail(copy, tmp_path, name, fn):
    _edit(copy, name, fn)
    with pytest.raises(AssertionError):
        check(copy, tmp_path)
