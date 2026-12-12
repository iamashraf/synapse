"""connectors and console-tools: the owner's connector file, and the tools made active through the real console routes."""
import json
from pathlib import Path
import stat

import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import PW, Env
from seed_fixtures import TEMPLATE, URL, seed  # noqa: F401  the fixture
from synapse import seedfile
from synapse.console.tools_api import ToolsConfig, load_connectors


def test_connectors_copy_the_template_once_and_then_leave_the_file_alone(seed):
    target = Path(seed.env["SEED_CONNECTORS_FILE"])
    assert seed("connectors", "--check") == 3 and not target.exists()
    assert seed("connectors", "--dry-run") == 3 and not target.exists()
    assert seed("connectors") == 0 and target.read_bytes() == TEMPLATE.read_bytes()
    assert "connectors.json: created" in seed.text and "recreate console agent" in seed.text
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    target.write_text(json.dumps({"connectors": [json.loads(TEMPLATE.read_text())["connectors"][0]]}))  # the owner's edit
    assert seed("connectors", "--force") == 0 and len(load_connectors(target)) == 1  # nothing replaces owner config
    assert seed("connectors", "--check") == 0 and "unchanged (1 connectors)" in seed.text


def test_a_broken_connectors_file_is_reported_and_never_replaced(seed):
    target = Path(seed.env["SEED_CONNECTORS_FILE"])
    target.parent.mkdir()
    target.write_text("{not json")
    assert seed("connectors", "--check") == 3 and seed("connectors") == 1 and "invalid" in seed.text
    assert target.read_text() == "{not json"


def test_connectors_without_the_sample_pack_and_no_file_is_a_missing_prerequisite(seed, capsys):
    assert seed("connectors", "--pack", "platform") == 2 and "no connector template" in capsys.readouterr().err


@pytest.fixture
def console(tmp_path, seed):
    conn = tmp_path / "conn" / "connectors.json"
    conn.parent.mkdir()
    conn.write_bytes(TEMPLATE.read_bytes())
    env = Env(tmp_path, tools=ToolsConfig(load_connectors(conn)))
    cred = seed.root / ".secrets" / "seed" / "console.env"
    cred.parent.mkdir(parents=True, mode=0o700)
    seedfile.write_section(cred, "operator", [("user", "alice", PW)])
    seed.http = TestClient(env.app, base_url=URL, headers={}, raise_server_exceptions=False)
    seed.env["SEED_CONSOLE_URL"] = URL
    seed.env_ = env
    return seed


def test_console_tools_become_active_and_a_second_run_changes_nothing(console):
    assert console("console-tools", "--check") == 3 and "tool/branch_lookup: create" in console.text
    assert console("console-tools", "--dry-run") == 3
    assert console("console-tools") == 0 and console.text.count("created") == 3
    tools = {t["name"]: t["state"] for t in console.env_.admin.get("/api/tools").json()["items"] if not t.get("builtin")}
    assert tools == {"branch_lookup": "active", "fx_quote": "active", "atm_check": "active"}
    assert console("console-tools") == 0 and console.text.count("unchanged") == 3 and "created" not in console.text
    assert console("console-tools", "--check") == 0
    assert PW not in console.text


def test_a_half_moved_tool_is_finished_and_a_foreign_one_is_left(console):
    a = console.env_.admin
    a.post("/api/tools", json={"name": "branch_lookup", "title": "Branch details", "connector": "demo_crm"}, headers=a.h)
    a.post("/api/tools/branch_lookup/approve", headers=a.h)
    a.post("/api/tools", json={"name": "fx_quote", "title": "Mine", "connector": "fx_rate"}, headers=a.h)
    assert console("console-tools", "--check") == 3
    assert console("console-tools") == 0
    assert "tool/branch_lookup: updated" in console.text and "tool/fx_quote: skipped-foreign" in console.text
    assert console("console-tools", "--check") == 3 and console("console-tools", "--force") == 0  # a tool cannot be edited: still skipped
    states = {t["name"]: t["state"] for t in a.get("/api/tools").json()["items"] if not t.get("builtin")}
    assert states == {"branch_lookup": "active", "fx_quote": "draft", "atm_check": "active"}


def test_console_tools_need_credentials_connectors_a_loopback_console_and_a_running_console(console, tmp_path, capsys):
    console.env["SEED_CONNECTORS_FILE"] = str(tmp_path / "nowhere.json")
    assert console("console-tools") == 2 and "run first: scripts/seed connectors" in capsys.readouterr().err
    console.env["SEED_CONNECTORS_FILE"] = str(tmp_path / "conn" / "connectors.json")
    console.env["SEED_CONSOLE_URL"] = "https://console.example.com"
    assert console("console-tools") == 2 and "loopback" in capsys.readouterr().err
    console.env["SEED_CONSOLE_URL"] = URL
    console.env["SEED_CONSOLE_CREDENTIALS"] = str(tmp_path / "missing.env")
    assert console("console-tools") == 2 and "run first: scripts/seed staff" in capsys.readouterr().err
    del console.env["SEED_CONSOLE_CREDENTIALS"]
    console.http = httpx.Client(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down"))), base_url=URL)
    assert console("console-tools") == 2 and "not ready" in capsys.readouterr().err


def test_a_wrong_operator_password_is_a_failed_step_that_names_no_password(console):
    seedfile.write_section(console.root / ".secrets" / "seed" / "console.env", "operator", [("user", "alice", "not-the-password")])
    assert console("console-tools") == 1 and "sign in as the seed operator: HTTP 401" in console.text
    assert "not-the-password" not in console.text



def test_the_list_names_console_tools_after_connectors(seed):
    assert seed("list") == 0 and "needs: connectors" in seed.text
