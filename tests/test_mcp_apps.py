"""The two demo apps behind the MCP server: CRM and card delivery."""
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from synapse.callstate.app import DEMO_CALLERS, SEED_CARD_PLAN
from synapse.callstate.demo_seed import _PLAN
from synapse.crm.app import create_app as crm_app
from synapse.delivery.app import create_app as delivery_app

ROOT = Path(__file__).resolve().parent.parent
NAMES = {**DEMO_CALLERS, **{cid: name for cid, name, _ in _PLAN}}
CRM_NAMES = {**NAMES, "C2002": "Bo Demo"}  # the CRM names Bo without the bank's test label
CARDS = {(c[1], c[0]) for c in SEED_CARD_PLAN} | {(cid, card) for cid, _, cards in _PLAN for card, _ in cards}


@pytest.fixture
def crm(tmp_path):
    return TestClient(crm_app(tmp_path / "crm.db"))


@pytest.fixture
def delivery(tmp_path):
    return TestClient(delivery_app(tmp_path / "delivery.db"))


def test_profile_for_every_demo_customer(crm):
    for cid, name in CRM_NAMES.items():
        body = crm.get(f"/customers/{cid}/profile").json()
        assert set(body) == {"name", "segment", "preferred_channel"} and body["name"] == name


def test_past_calls_are_the_last_five_newest_first(crm):
    calls = crm.get("/customers/C1001/past-calls").json()["calls"]
    assert len(calls) == 5 and set(calls[0]) == {"date", "reason", "outcome"}
    assert [c["date"] for c in calls] == sorted((c["date"] for c in calls), reverse=True)


def test_open_ticket_is_listed_and_survives_a_restart(crm, tmp_path):
    before = crm.get("/customers/C1001/tickets").json()["tickets"]
    assert before and set(before[0]) == {"id", "topic", "status"}
    made = crm.post("/customers/C1001/tickets", json={"topic": "card", "note": "card not working"})
    assert made.status_code == 201 and made.json()["status"] == "open"
    again = TestClient(crm_app(tmp_path / "crm.db"))
    assert again.get("/customers/C1001/tickets").json()["tickets"] == [made.json(), *before]


@pytest.mark.parametrize("body", [{"topic": "refund", "note": "x"}, {"topic": "card", "note": "x" * 101},
                                  {"topic": "card", "note": ""}, {"topic": "card", "note": "x", "customer_id": "C1002"}])
def test_ticket_input_is_strict(crm, body):
    assert crm.post("/customers/C1001/tickets", json=body).status_code == 422


def test_unknown_and_malformed_customers(crm, delivery):
    for path in ("profile", "past-calls", "tickets"):
        assert crm.get(f"/customers/C9999/{path}").status_code == 404
    assert crm.post("/customers/C9999/tickets", json={"topic": "card", "note": "x"}).status_code == 404
    assert crm.get("/customers/nope/profile").status_code == 422
    assert delivery.get("/customers/C9999/delivery").status_code == 404


def test_track_a_replacement_card(delivery):
    body = delivery.get("/customers/C1001/delivery").json()
    assert set(body) == {"status", "carrier_step", "expected_date"} and body["status"] == "in_transit"


def test_orders_are_for_cards_the_bank_seeds(tmp_path, delivery):
    import sqlite3
    rows = sqlite3.connect(tmp_path / "delivery.db").execute("SELECT customer_id, card_id FROM orders").fetchall()
    assert rows and set(rows) <= CARDS


def test_change_address_only_before_delivery(delivery, tmp_path):
    new = {"address": "2 New Street, Leeds"}
    assert delivery.put("/customers/C1001/delivery/address", json=new).json() == new
    assert delivery.put("/customers/C1002/delivery/address", json=new).status_code == 409
    assert delivery.put("/customers/C9999/delivery/address", json=new).status_code == 404
    assert delivery.put("/customers/C1001/delivery/address", json={"address": "x" * 101}).status_code == 422


def test_compose_keeps_the_apps_on_a_private_network():
    doc = yaml.safe_load((ROOT / "deploy/compose.mcp-apps.yaml").read_text())
    assert doc["networks"]["apps"] == {"internal": True}
    for name in ("crm", "delivery"):
        service = doc["services"][name]
        assert service["networks"] == ["apps"] and "ports" not in service
        assert service["command"] == ["python", "-m", f"synapse.{name}"]


def test_only_the_mcp_server_joins_the_apps_network_and_it_serves_mtls():
    doc = yaml.safe_load((ROOT / "deploy/compose.mcp-apps.yaml").read_text())
    assert {n for n, s in doc["services"].items() if "apps" in s.get("networks", [])} == {"crm", "delivery", "mcp", "mcp-sample"}
    mcp = doc["services"]["mcp"]
    assert mcp["command"] == ["python", "-m", "synapse.mcpserver"] and "ports" not in mcp
    assert {"TLS_SERVER_DIR", "TLS_CLIENT_DIR"} <= set(mcp["environment"]) and mcp["environment"]["CALLSTATE_URL"].startswith("https://")
    assert doc["services"]["agent"]["environment"]["MCP_URL"] == "https://mcp:8822/mcp/"


def test_the_server_reads_the_crm_file_read_only_and_names_the_sample_upstream():
    doc = yaml.safe_load((ROOT / "deploy/compose.mcp-apps.yaml").read_text())
    mcp, crm = doc["services"]["mcp"], doc["services"]["crm"]
    assert "crm-data:/data" in crm["volumes"] and "crm-data:/data/crm:ro" in mcp["volumes"]  # a sql write tool fails: the file is ro
    assert mcp["environment"]["MCP_SQL_CRM"] == "/data/crm/" + Path(crm["environment"]["CRM_DB"]).name
    assert mcp["environment"]["MCP_UPSTREAMS"] == "sample=http://mcp-sample:8823/mcp/"
    assert mcp["depends_on"]["mcp-sample"] == {"condition": "service_healthy"}


def test_the_sample_upstream_is_least_privilege():
    s = yaml.safe_load((ROOT / "deploy/compose.mcp-apps.yaml").read_text())["services"]["mcp-sample"]
    assert s["command"] == ["python", "-m", "synapse.mcpserver.sample"] and s["networks"] == ["apps"]
    assert s["read_only"] and s["cap_drop"] == ["ALL"] and s["security_opt"] == ["no-new-privileges"]
    assert "ports" not in s and "volumes" not in s and "secrets" not in s
    assert set(s["environment"]) == {"MCP_SAMPLE_HOST", "MCP_SAMPLE_PORT"}


def test_a_restart_applies_seed_edits_and_new_seed_rows_to_an_existing_volume(tmp_path):
    import sqlite3
    crm_db, dl_db = tmp_path / "crm.db", tmp_path / "delivery.db"
    crm_app(crm_db), delivery_app(dl_db)
    with sqlite3.connect(crm_db) as c:
        c.execute("UPDATE customers SET name='Old Label' WHERE id='C2002'")
        c.execute("DELETE FROM customers WHERE id='C2006'")
    with sqlite3.connect(dl_db) as c:
        c.execute("UPDATE orders SET address='Changed Road, Leeds' WHERE customer_id='C1001'")
        c.execute("DELETE FROM orders WHERE customer_id='C2003'")
    crm, dl = TestClient(crm_app(crm_db)), TestClient(delivery_app(dl_db))
    assert crm.get("/customers/C2002/profile").json()["name"] == "Bo Demo"
    assert crm.get("/customers/C2006/profile").status_code == 200
    assert dl.get("/customers/C2003/delivery").status_code == 200
    assert sqlite3.connect(dl_db).execute("SELECT address FROM orders WHERE customer_id='C1001'").fetchone()[0] == "Changed Road, Leeds"


def test_an_address_change_is_recorded_with_the_old_address(tmp_path):
    import sqlite3
    path = tmp_path / "d.db"
    c = TestClient(delivery_app(path))
    assert c.put("/customers/C1001/delivery/address", json={"address": "9 New Road, Bath"}).status_code == 200
    assert c.put("/customers/C1002/delivery/address", json={"address": "9 New Road, Bath"}).status_code == 409
    rows = sqlite3.connect(path).execute("SELECT customer_id, old, new FROM address_changes").fetchall()
    assert rows == [("C1001", "14 Harbour Road, Bristol", "9 New Road, Bath")]
