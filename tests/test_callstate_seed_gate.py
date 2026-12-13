"""The bank's sample customers (C1001, C1002): call-state never seeds them at start, with or without the demo flag. The
`seed-bank` one-shot inserts them with random credentials, written to the 0600 seed file and nowhere else. These tests run the
real seed: the fixed test fixture is off (real_seed)."""
import os
import sqlite3
import stat

import pytest
from fastapi.testclient import TestClient

from synapse import seedfile
from synapse.callstate import bankdata, demo_seed
from tests.test_callstate_store import ORIGIN, make_app, mk

pytestmark = pytest.mark.real_seed
ENV = {"SYNAPSE_DEMO_SEED": "1"}


def start(tmp_path, monkeypatch, flag, name="a"):
    d = tmp_path / name
    d.mkdir(mode=0o700)
    monkeypatch.delenv("SEED_CREDENTIALS_FILE", raising=False)
    if flag:
        monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    else:
        monkeypatch.delenv("SYNAPSE_DEMO_SEED", raising=False)
    return make_app(d), d, d / "bank.env"


def seed(d, path, env=ENV, **kw):
    return demo_seed.seed_bank(str(d / "state.db"), str(path), env=env, **kw)


def rows(d, sql):
    return sqlite3.connect(d / "state.db").execute(sql).fetchall()


def creds(path):
    return {(kind, name): secret for kind, name, secret in seedfile.read_section(path, "bank")}


def verify(app, pin, last4, cid="C1001"):
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = mk(app)
    r = c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": cid, "pin": pin, "card_last4": last4},
               headers={"X-Keypad-Token": call["keypad_token"]})
    return r, app.state.calls[call["call_id"]]["record"].tier


def counts(d):
    return [rows(d, f"SELECT count(*) FROM {t}")[0][0] for t in ("customers", "cards", "accounts", "transactions")]


@pytest.mark.parametrize("flag", [None, "", True])
def test_start_seeds_nothing_with_or_without_the_flag(tmp_path, monkeypatch, flag):
    app, d, path = start(tmp_path, monkeypatch, flag)
    assert counts(d) == [0, 0, 0, 0]
    assert not path.exists()
    for cid, pin, last4 in (("C1001", "4821", "1111"), ("C1002", "7305", "3333")):
        r, tier = verify(app, pin, last4, cid)
        assert r.status_code == 401 and tier != "strong_verified"


def test_a_restart_with_the_flag_still_seeds_nothing(tmp_path, monkeypatch):
    _, d, _ = start(tmp_path, monkeypatch, True)
    make_app(d)
    assert counts(d) == [0, 0, 0, 0]


def test_seed_bank_inserts_the_data_files_customers_and_verifies_without_a_restart(tmp_path, monkeypatch):
    app, d, path = start(tmp_path, monkeypatch, True)
    assert seed(d, path) is True
    c = creds(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert counts(d) == [2, 3, 2, 4]
    pin, last4 = c[("pin", "C1001")], c[("debit-last4", "C1001")]
    assert len(pin) == 4 and pin.isdigit() and len(last4) == 4 and last4.isdigit()
    r, tier = verify(app, pin, last4)
    assert r.status_code == 200 and tier == "strong_verified"
    if (pin, last4) != ("4821", "1111"):  # one chance in 10^8 that the random pair is the old one
        r, tier = verify(app, "4821", "1111")
        assert r.status_code == 401 and tier != "strong_verified"
    assert rows(d, "SELECT contact FROM customers WHERE id='C1001'") == [("+44 7700 900101",)]


def test_seed_bank_is_idempotent_and_leaves_the_file_alone(tmp_path, monkeypatch):
    _, d, path = start(tmp_path, monkeypatch, True)
    seed(d, path)
    before, text = creds(path), path.read_bytes()
    assert seed(d, path) is False
    assert creds(path) == before and path.read_bytes() == text and counts(d) == [2, 3, 2, 4]


def test_seed_bank_stores_the_date_of_birth_hash_when_a_pepper_is_set(tmp_path, monkeypatch):
    _, d, path = start(tmp_path, monkeypatch, True)
    pepper = tmp_path / "pepper"
    pepper.write_text("p" * 40)
    os.chmod(pepper, 0o600)
    seed(d, path, env={**ENV, "DOB_PEPPER_FILE": str(pepper)})
    assert rows(d, "SELECT id, dob_hash IS NOT NULL FROM customers ORDER BY id") == [("C1001", 1), ("C1002", 1)]


def test_seed_bank_refuses_without_the_flag_or_on_the_tls_posture(tmp_path, monkeypatch):
    _, d, path = start(tmp_path, monkeypatch, False)
    for env in ({}, {"SYNAPSE_DEMO_SEED": "1", "SYNAPSE_REQUIRE_TLS": "1"}):
        with pytest.raises(ValueError):
            seed(d, path, env=env)
    assert counts(d) == [0, 0, 0, 0] and not path.exists()


def test_seed_bank_without_tables_asks_for_a_start_first(tmp_path):
    with pytest.raises(ValueError, match="start call-state first"):
        seed(tmp_path, tmp_path / "bank.env")


def test_seed_bank_takes_another_data_file(tmp_path, monkeypatch):
    _, d, path = start(tmp_path, monkeypatch, True)
    rows_ = bankdata.customers()[:1]
    assert seed(d, path, rows=rows_)
    assert counts(d) == [1, 2, 1, 3] and set(creds(path)) >= {("pin", "C1001")} and ("pin", "C1002") not in creds(path)
    assert seed(d, path)  # the missing one is added, the first one's credentials stay
    assert counts(d) == [2, 3, 2, 4] and ("pin", "C1001") in creds(path) and ("pin", "C1002") in creds(path)


def test_two_seeds_get_different_credentials_and_only_the_hash_is_stored(tmp_path, monkeypatch):
    seen = []
    for name in ("a", "b"):
        _, d, path = start(tmp_path, monkeypatch, True, name)
        seed(d, path)
        seen.append(creds(path))
        hashes = [r[0] for r in rows(d, "SELECT pin_hash FROM customers")]
        assert len(hashes) == 2 and all(isinstance(h, bytes) and len(h) == 64 for h in hashes)  # scrypt, not the digits
    assert seen[0] != seen[1]


def test_every_pin_and_card_ending_is_four_digits_and_card_endings_differ(tmp_path, monkeypatch):
    _, d, path = start(tmp_path, monkeypatch, True)
    seed(d, path)
    c = creds(path)
    ends = [c[(k, cid)] for k, cid in (("debit-last4", "C1001"), ("credit-last4", "C1001"), ("debit-last4", "C1002"))]
    assert len(set(ends)) == 3 and all(len(v) == 4 and v.isdigit() for v in [*ends, c[("pin", "C1001")], c[("pin", "C1002")]])


def test_a_restart_keeps_the_seeded_bank_and_the_file(tmp_path, monkeypatch):
    _, d, path = start(tmp_path, monkeypatch, True)
    seed(d, path)
    before = creds(path)
    app2 = make_app(d)
    assert creds(path) == before
    r, tier = verify(app2, before[("pin", "C1001")], before[("debit-last4", "C1001")])
    assert r.status_code == 200 and tier == "strong_verified"


def test_a_seed_file_that_cannot_be_written_leaves_no_customers(tmp_path, monkeypatch):
    _, d, _ = start(tmp_path, monkeypatch, True)
    bad = d / "bad.env"
    bad.write_text("")
    bad.chmod(0o644)  # seedfile refuses anything but 0600
    with pytest.raises(seedfile.SeedFileError):
        seed(d, bad)
    assert counts(d) == [0, 0, 0, 0]  # the whole seed transaction rolled back


def test_the_simulator_route_gives_the_generated_card_ending(tmp_path, monkeypatch):
    f = tmp_path / "staff"
    f.write_text("stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    app, d, path = start(tmp_path, monkeypatch, True)
    seed(d, path)
    r = TestClient(app, base_url=ORIGIN).get("/demo/simulator", headers={"X-Staff-Token": "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"})
    c = creds(path)
    assert {x["customer_id"]: x["card_last4"] for x in r.json()["callers"]} == {"C1001": c[("debit-last4", "C1001")], "C1002": c[("debit-last4", "C1002")]}
    assert not any(p in r.text for p in (c[("pin", "C1001")], c[("pin", "C1002")]))
