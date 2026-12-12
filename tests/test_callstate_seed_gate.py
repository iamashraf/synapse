"""The bank's demo customers (C1001, C1002): none without SYNAPSE_DEMO_SEED=1, random credentials with it, written to the 0600 seed
file and nowhere else. These tests run the real seed: the fixed test fixture is off (real_seed)."""
import sqlite3
import stat

import pytest
from fastapi.testclient import TestClient

from synapse import seedfile
from tests.test_callstate_store import ORIGIN, make_app, mk, worker

pytestmark = pytest.mark.real_seed
OLD = ("4821", "7305", "1111", "2222", "3333")  # what the source used to hold


def start(tmp_path, monkeypatch, flag, name="a"):
    d = tmp_path / name
    d.mkdir(mode=0o700)
    monkeypatch.setenv("SEED_CREDENTIALS_FILE", str(d / "bank.env"))
    if flag:
        monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    else:
        monkeypatch.delenv("SYNAPSE_DEMO_SEED", raising=False)
    app = make_app(d)
    return app, d, d / "bank.env"


def rows(d, sql):
    return sqlite3.connect(d / "state.db").execute(sql).fetchall()


def creds(path):
    got = {}
    for kind, name, secret in seedfile.read_section(path, "bank"):
        got[(kind, name)] = secret
    return got


def verify(app, pin, last4, cid="C1001"):
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = mk(app)
    r = c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": cid, "pin": pin, "card_last4": last4},
               headers={"X-Keypad-Token": call["keypad_token"]})
    return r, app.state.calls[call["call_id"]]["record"].tier


@pytest.mark.parametrize("flag", [None, ""])
def test_without_the_flag_no_customer_pin_or_card_exists(tmp_path, monkeypatch, flag):
    app, d, path = start(tmp_path, monkeypatch, flag)
    if flag is not None:
        monkeypatch.setenv("SYNAPSE_DEMO_SEED", flag)
    assert [rows(d, f"SELECT count(*) FROM {t}")[0][0] for t in ("customers", "cards", "accounts", "transactions")] == [0, 0, 0, 0]
    assert not path.exists()
    for cid, pin, last4 in (("C1001", "4821", "1111"), ("C1002", "7305", "3333")):
        r, tier = verify(app, pin, last4, cid)
        assert r.status_code == 401 and tier != "strong_verified"


def test_a_restart_without_the_flag_does_not_seed_a_bank_that_has_customers(tmp_path, monkeypatch):
    app, d, _ = start(tmp_path, monkeypatch, None)
    sqlite3.connect(d / "state.db").execute("INSERT INTO customers(id,salt,pin_hash) VALUES('C9','s','h')").connection.commit()
    make_app(d)
    assert rows(d, "SELECT id FROM customers") == [("C9",)] and rows(d, "SELECT count(*) FROM accounts") == [(0,)]


def test_with_the_flag_the_generated_credentials_verify_and_the_old_literals_do_not(tmp_path, monkeypatch):
    app, d, path = start(tmp_path, monkeypatch, True)
    c = creds(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    pin, last4 = c[("pin", "C1001")], c[("debit-last4", "C1001")]
    assert len(pin) == 4 and pin.isdigit() and len(last4) == 4 and last4.isdigit()
    r, tier = verify(app, pin, last4)
    assert r.status_code == 200 and tier == "strong_verified"
    if (pin, last4) != ("4821", "1111"):  # one chance in 10^8 that the random pair is the old one
        r, tier = verify(app, "4821", "1111")
        assert r.status_code == 401 and tier != "strong_verified"


def test_two_seeds_get_different_credentials_and_only_the_hash_is_stored(tmp_path, monkeypatch):
    seen = []
    for name in ("a", "b"):
        _, d, path = start(tmp_path, monkeypatch, True, name)
        seen.append(creds(path))
        hashes = [r[0] for r in rows(d, "SELECT pin_hash FROM customers")]
        assert len(hashes) == 2 and all(isinstance(h, bytes) and len(h) == 64 for h in hashes)  # scrypt, not the digits
    assert seen[0] != seen[1]


def test_every_pin_and_card_ending_is_four_digits_and_card_endings_differ(tmp_path, monkeypatch):
    _, _, path = start(tmp_path, monkeypatch, True)
    c = creds(path)
    ends = [c[(k, cid)] for k, cid in (("debit-last4", "C1001"), ("credit-last4", "C1001"), ("debit-last4", "C1002"))]
    assert len(set(ends)) == 3 and all(len(v) == 4 and v.isdigit() for v in [*ends, c[("pin", "C1001")], c[("pin", "C1002")]])


def test_a_restart_keeps_the_credentials_and_the_file(tmp_path, monkeypatch):
    app, d, path = start(tmp_path, monkeypatch, True)
    before = creds(path)
    app2 = make_app(d)
    assert creds(path) == before
    r, tier = verify(app2, before[("pin", "C1001")], before[("debit-last4", "C1001")])
    assert r.status_code == 200 and tier == "strong_verified"


def test_a_seed_file_that_cannot_be_written_leaves_no_customers(tmp_path, monkeypatch):
    d = tmp_path / "x"
    d.mkdir(mode=0o700)
    bad = d / "bank.env"
    bad.write_text("")
    bad.chmod(0o644)  # seedfile refuses anything but 0600
    monkeypatch.setenv("SEED_CREDENTIALS_FILE", str(bad))
    monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    with pytest.raises(seedfile.SeedFileError):
        make_app(d)
    assert rows(d, "SELECT count(*) FROM sqlite_master WHERE name='customers'") == [(0,)]  # the whole seed transaction rolled back


def test_the_simulator_route_gives_the_generated_card_ending(tmp_path, monkeypatch):
    import os
    f = tmp_path / "staff"
    f.write_text("stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    app, _, path = start(tmp_path, monkeypatch, True)
    r = TestClient(app, base_url=ORIGIN).get("/demo/simulator", headers={"X-Staff-Token": "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"})
    c = creds(path)
    assert {x["customer_id"]: x["card_last4"] for x in r.json()["callers"]} == {"C1001": c[("debit-last4", "C1001")], "C1002": c[("debit-last4", "C1002")]}
    assert not any(p in r.text for p in (c[("pin", "C1001")], c[("pin", "C1002")]))
