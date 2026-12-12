"""Call-state writes the opaque customer ref, never the bank id, to its audit log and its HMAC chain; an erase tombstones it."""
import re

from fastapi.testclient import TestClient
from test_forget_me import Memory, as_peer
from test_voice_callstate import ORIGIN, STAFF, audit, keypad, make_env, record, staff_file  # noqa: F401 (autouse fixture)
from test_callstate_policy import all_rows, make_chain

from synapse.audit.keys import KeyRing
from synapse.audit.verify import verify_dir
from synapse.callstate import customer_refs as refs
from synapse.tls.policies import CALLSTATE

BANK_ID = re.compile(r"C[0-9]{4}")


def ref(env, cid="C1001"):
    return refs.ref_of(env.app.state.bank, cid)


def test_the_bank_seed_is_backfilled_with_names(tmp_path):
    e = make_env(tmp_path)
    for cid, name in (("C1001", "Marta Lindqvist"), ("C1002", "Daniel Osei")):
        assert refs.resolve(e.app.state.bank, ref(e, cid))["display_name"] == name


def test_audit_and_chain_rows_carry_the_ref_not_the_bank_id(tmp_path):
    chain = make_chain(tmp_path)
    e = make_env(tmp_path, audit_chain=chain)
    assert keypad(e).status_code == 200 and record(e)["tier"] == "strong_verified"
    rows = audit(e)
    assert [r["customer_id"] for r in rows if r["action"] == "verify"] == [ref(e)]
    assert not any(BANK_ID.fullmatch(str(r.get("customer_id"))) for r in rows)
    chained = all_rows(chain)
    assert ref(e) in {r.get("customer") for r in chained}
    assert not any(BANK_ID.fullmatch(str(r.get("customer"))) for r in chained)
    assert verify_dir(chain.log_dir, KeyRing(tmp_path / "keys")).ok  # the ref rows verify like any other


def test_no_bank_id_or_tail_anywhere_in_the_logs_after_verify_action_unlock_and_forget(tmp_path):
    chain, mem = make_chain(tmp_path), Memory(tmp_path)
    e = make_env(tmp_path, audit_chain=chain, memory_delete=mem)
    keypad(e, pin="0000")  # a miss first
    assert keypad(e).status_code == 200
    e.c.post(f"/calls/{e.id}/action/list_cards", json={"card": ""}, headers=e.auth)
    console = TestClient(as_peer(e.app, CALLSTATE, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    for path in ("/admin/customers/C1001/pin_unlock", "/admin/customers/C9999/pin_unlock", "/admin/customers/C1001/forget"):
        assert console.post(path, headers={**STAFF, "X-Staff-Id": "sup-0001"}).status_code == 200
    text = e.audit_path.read_text() + "".join(f.read_text() for f in chain.log_dir.glob("audit-*.jsonl"))
    assert "forget_me" in text and "pin_unlock" in text and "list_cards" in text
    assert not re.search(r"\bC[0-9]{4}\b|C\*\*", text)


def test_a_failed_verify_of_an_unknown_id_writes_no_customer(tmp_path):
    e = make_env(tmp_path)
    keypad(e, cid="C9999")
    assert all(r["customer_id"] is None for r in audit(e))


def test_the_ref_route_is_console_only_and_maps_both_ways(tmp_path):
    e = make_env(tmp_path)
    path = "/staff/customers/ref"
    for peer in ("agent", "browser", "retention", None):
        c = TestClient(as_peer(e.app, CALLSTATE, peer), base_url=ORIGIN, headers={"Origin": ORIGIN})
        assert c.post(path, json={"customer_id": "C1001"}, headers=STAFF).status_code == 403
    c = TestClient(as_peer(e.app, CALLSTATE, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post(path, json={"customer_id": "C1001"}).status_code in (401, 403)  # the staff token too
    r = c.post(path, json={"customer_id": "C1001"}, headers=STAFF).json()["ref"]
    assert r == ref(e) and c.post(path, json={"customer_id": "C9999"}, headers=STAFF).json() == {"ref": None}
    assert c.post(path, json={"ref": r}, headers=STAFF).json() == {"ref": r, "customer_id": "C1001", "display_name": "Marta Lindqvist", "status": "active"}
    assert c.post(path, json={"ref": "cus_" + "b" * 30}, headers=STAFF).status_code == 404
    for bad in ({}, {"customer_id": "C1001", "ref": r}, {"ref": "x" + r}, {"customer_id": "1001"}):
        assert c.post(path, json=bad, headers=STAFF).status_code == 422


def test_erase_tombstones_the_mapping_and_the_row_keeps_the_old_ref(tmp_path):
    mem = Memory(tmp_path)
    e = make_env(tmp_path, memory_delete=mem)
    old = ref(e)
    staff = TestClient(as_peer(e.app, CALLSTATE, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert staff.post("/admin/customers/C1001/forget", headers=STAFF).json() == {"done": True}
    assert audit(e)[-1]["customer_id"] == old
    assert refs.resolve(e.app.state.bank, old) == {"ref": old, "customer_id": None, "display_name": None, "status": "erased"}
    assert refs.is_ref(ref(e)) and ref(e) != old  # the bank row survives with a fresh, unlinked ref
