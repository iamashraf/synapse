"""lines: phone lines made through POST /api/lines and the rebind route, only for published flow versions."""
import json

import pytest
from fastapi.testclient import TestClient

from console_fixtures import PW, Env
from seed_fixtures import ROOT, URL, seed  # noqa: F401  the fixture
from synapse import seedfile
from synapse.seeding import __main__ as seed_main, lines as seed_lines, registry

NAME = "lost_card_line"
WANT = {"id": "cards", "label": "Cards", "number": "+15550100003", "flow": NAME, "version": "v001", "exposure": "public"}


def write_pack(seed, *lines):
    seed.wanted[:] = lines  # the fixture's pack is a link to the real one: the tests choose their own lines


@pytest.fixture
def console(tmp_path, seed, monkeypatch):
    monkeypatch.setitem(registry.REGISTRY, "lines", seed_lines.CONSTRUCT)
    monkeypatch.setattr(seed_main, "ORDER", (*seed_main.ORDER, "lines"))
    seed.wanted = []
    monkeypatch.setattr(seed_lines, "_wanted", lambda ctx: seed.wanted)
    env = Env(tmp_path, "two")
    cred = seed.root / ".secrets" / "seed" / "console.env"
    cred.parent.mkdir(parents=True, mode=0o700)
    seedfile.write_section(cred, "operator", [("user", "alice", PW)])
    seed.http = TestClient(env.app, base_url=URL, headers={}, raise_server_exceptions=False)
    seed.env["SEED_CONSOLE_URL"] = URL
    seed.env_ = env
    write_pack(seed, WANT, {**WANT, "id": "second", "number": None, "version": "v002"})
    return seed


def live(c):
    return {x["id"]: (x["flow"], x["version"]) for x in c.get("/api/lines").json()["items"]}


def test_lines_are_created_and_a_second_run_changes_nothing(console):
    assert console("lines", "--check") == 3 and "line/cards: create" in console.text
    assert console("lines", "--dry-run") == 3 and live(console.env_.admin) == {}
    assert console("lines") == 0 and console.text.count("created") == 2
    assert live(console.env_.admin) == {"cards": (NAME, "v001"), "second": (NAME, "v002")}
    assert console("lines") == 0 and console.text.count("unchanged") == 2 and "created" not in console.text
    assert console("lines", "--check") == 0 and PW not in console.text


def test_a_line_on_another_version_is_rebound(console):
    a = console.env_.admin
    a.post("/api/lines", json={"id": "cards", "label": "Cards", "flow": NAME, "version": "v002"}, headers=a.h)
    assert console("lines", "--check") == 3 and "line/cards: update" in console.text
    assert console("lines") == 0 and "line/cards: updated" in console.text
    assert live(a)["cards"] == (NAME, "v001") and console("lines", "--check") == 0


def test_a_number_on_another_line_is_foreign_and_left(console):
    a = console.env_.admin
    a.post("/api/lines", json={"id": "mine", "label": "Mine", "number": "+15550100003", "flow": NAME, "version": "v001"}, headers=a.h)
    assert console("lines", "--check") == 3
    assert console("lines") == 0 and "line/cards: skipped-foreign" in console.text and "line/mine: extra" in console.text
    assert set(live(a)) == {"mine", "second"}


def test_an_unpublished_version_is_invalid_and_never_created(console):
    write_pack(console, {**WANT, "version": "v009"})
    assert console("lines") == 1 and "line/cards: invalid" in console.text and "publish it first" in console.text
    assert live(console.env_.admin) == {} and console("lines", "--check") == 3


def test_the_sample_bank_lines_are_the_committed_entrypoints_and_all_bindable():
    want = json.loads((ROOT / "seed" / "sample-bank" / "lines.json").read_text())["lines"]
    committed = json.loads((ROOT / "flows" / "entrypoints.json").read_text())["lines"]
    reg = json.loads((ROOT / "flows" / "registry.json").read_text())["flows"]
    assert {w["id"]: {k: v for k, v in w.items() if k != "id"} for w in want} == committed
    assert all(reg[w["flow"]]["versions"][w["version"]]["state"] in seed_lines.BINDABLE for w in want)
