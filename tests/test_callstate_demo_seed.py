import logging
import os
import sqlite3
import sys

import pytest
import statedb
from fastapi.testclient import TestClient

from synapse.callstate import __main__ as entry
from synapse import seedfile
from synapse.callstate import demo_seed
from synapse.callstate.app import _dob_hash, create_app

ORIGIN = "http://127.0.0.1:8800"
ENV = {"SYNAPSE_DEMO_SEED": "1"}


class Writer:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, path, section, entries):
        if self.fail:
            raise OSError("disk full")
        self.calls.append((path, section, list(entries)))
        seedfile.write_section(path, section, [("x", "y", "z")])  # a real 0600 file, so the real reader accepts it


class Disp:
    def dispatch(self, *a):
        pass


@pytest.fixture
def world(tmp_path):
    db = str(tmp_path / "state.db")
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), state_db=db)
    return app, db, str(tmp_path / "seed.env")


def creds(entries):
    out = {}
    for kind, name, secret in entries:
        out.setdefault(name, {}).setdefault(kind, []).append(secret)
    return out


def verify(app, cid, pin, last4):
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = c.post("/calls").json()
    h = {"X-Keypad-Token": call["keypad_token"]}
    wh = {"Authorization": f"Bearer {app.state.calls[call['call_id']]['worker_token']}"}
    c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=wh)  # verify needs a recorded participant
    code = c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": cid, "pin": pin, "card_last4": last4}, headers=h).status_code
    c.post(f"/calls/{call['call_id']}/end", headers=h)  # frees the per-client call slot
    return code


def rows(db, q):
    with statedb.open_db(db) as c:
        return c.execute(q).fetchall()


def test_refuses_without_flag_and_in_product_posture(world):
    _, db, out = world
    w = Writer()
    with pytest.raises(ValueError, match="SYNAPSE_DEMO_SEED=1"):
        demo_seed.seed_demo(db, out, env={}, write_section=w)
    with pytest.raises(ValueError, match="product posture"):
        demo_seed.seed_demo(db, out, env={**ENV, "SYNAPSE_REQUIRE_TLS": "1"}, write_section=w)
    assert not w.calls and not rows(db, "SELECT * FROM customers WHERE id LIKE 'C2%'")


def test_refuses_when_tables_missing(tmp_path):
    db = str(tmp_path / "empty.db")
    sqlite3.connect(db).close()
    with pytest.raises(ValueError, match="start call-state first"):
        demo_seed.seed_demo(db, str(tmp_path / "o"), env=ENV, write_section=Writer())


def test_creates_three_customers_with_cards_and_they_verify(world):
    app, db, out = world
    w = Writer()
    demo_seed.seed_demo(db, out, env=ENV, write_section=w)
    assert [r[0] for r in rows(db, "SELECT id FROM customers WHERE id LIKE 'C2%' ORDER BY id")] == ["C2001", "C2002", "C2003"]
    counts = dict(rows(db, "SELECT customer_id, COUNT(*) FROM cards WHERE customer_id LIKE 'C2%' GROUP BY 1"))
    assert counts == {"C2001": 1, "C2002": 1, "C2003": 2}
    assert len(w.calls) == 1 and w.calls[0][1] == "callers"
    cr = creds(w.calls[0][2])
    assert set(cr) == {"Ana Demo", "Bo Demo (DOB check fails)", "Cy Demo"}
    assert [len(v["card-last4"]) for v in cr.values()] == [1, 1, 2]
    assert cr["Bo Demo (DOB check fails)"]["dob"] == ["no DOB pepper"]
    for v in cr.values():
        pin, cid = v["pin"][0], v["customer-id"][0]
        assert len(pin) == 4 and pin.isdigit()
        for l4 in v["card-last4"]:
            assert verify(app, cid, pin, l4) == 200
        wrong = f"{(int(pin) + 1) % 10000:04d}"
        assert verify(app, cid, wrong, v["card-last4"][0]) == 401


def test_reset_regenerates_and_old_pin_stops_working(world):
    app, db, out = world
    w = Writer()
    demo_seed.seed_demo(db, out, env=ENV, write_section=w)
    demo_seed.seed_demo(db, out, reset=True, env=ENV, write_section=w)
    a, b = (creds(c[2])["Ana Demo"] for c in w.calls)
    assert len(w.calls) == 2
    assert (a["pin"], a["card-last4"]) != (b["pin"], b["card-last4"])
    assert verify(app, "C2001", b["pin"][0], b["card-last4"][0]) == 200
    assert verify(app, "C2001", a["pin"][0], a["card-last4"][0]) == 401


def test_second_run_is_a_noop_and_missing_section_reseeds(world):
    _, db, out = world
    w = Writer()
    demo_seed.seed_demo(db, out, env=ENV, write_section=w)
    before = rows(db, "SELECT * FROM customers ORDER BY id") + rows(db, "SELECT * FROM cards ORDER BY card_id")
    demo_seed.seed_demo(db, out, env=ENV, write_section=w)
    assert len(w.calls) == 1
    assert before == rows(db, "SELECT * FROM customers ORDER BY id") + rows(db, "SELECT * FROM cards ORDER BY card_id")
    seedfile.remove_section(__import__("pathlib").Path(out), "callers")  # section lost: rows exist, so credentials are re-issued
    demo_seed.seed_demo(db, out, env=ENV, write_section=w)
    assert len(w.calls) == 2 and rows(db, "SELECT COUNT(*) FROM customers")[0][0] == 5


def test_bank_rows_c1001_c1002_untouched(world):
    _, db, out = world
    q = "SELECT * FROM customers WHERE id LIKE 'C1%' ORDER BY id"
    c = "SELECT * FROM cards WHERE customer_id LIKE 'C1%' ORDER BY card_id"
    before = rows(db, q), rows(db, c)
    demo_seed.seed_demo(db, out, reset=True, env=ENV, write_section=Writer())
    assert (rows(db, q), rows(db, c)) == before and len(before[0]) == 2


def test_no_secret_reaches_output_or_logs(world, capsys, caplog):
    _, db, out = world
    w = Writer()
    caplog.set_level(logging.DEBUG)
    demo_seed.seed_demo(db, out, env=ENV, write_section=w)
    seen = capsys.readouterr()
    text = seen.out + seen.err + caplog.text
    secrets_ = [e[2] for e in w.calls[0][2] if e[0] != "customer-id"]
    assert secrets_ and not [s for s in secrets_ if s in text]


def test_failing_writer_rolls_the_db_back(world):
    _, db, out = world
    with pytest.raises(OSError):
        demo_seed.seed_demo(db, out, env=ENV, write_section=Writer(fail=True))
    assert not rows(db, "SELECT * FROM customers WHERE id LIKE 'C2%'")
    assert not rows(db, "SELECT * FROM cards WHERE customer_id LIKE 'C2%'")


PEPPER = "p" * 40


@pytest.fixture
def pepper_env(tmp_path):
    f = tmp_path / "pepper"
    f.write_text(PEPPER)
    f.chmod(0o600)
    return {**ENV, "DOB_PEPPER_FILE": str(f)}


def dob_rows(db):
    return rows(db, "SELECT id, dob_salt, dob_hash FROM customers WHERE id LIKE 'C2%' ORDER BY id")


def test_with_a_pepper_every_demo_dob_is_hashed_and_verifies(world, pepper_env):
    _, db, out = world
    w = Writer()
    demo_seed.seed_demo(db, out, env=pepper_env, write_section=w)
    dobs = {e[1]: e[2] for e in w.calls[0][2] if e[0] == "dob"}
    assert len(dobs) == 3
    names = {"C2001": "Ana Demo", "C2002": "Bo Demo (DOB check fails)", "C2003": "Cy Demo"}
    for cid, salt, h in dob_rows(db):
        assert h is not None
        if cid == "C2002":  # a deliberate decoy: the file's DOB must not match the stored hash
            assert _dob_hash(dobs[names[cid]], salt, PEPPER) != h and _dob_hash(demo_seed.DECOY_DOB, salt, PEPPER) == h
        else:
            assert _dob_hash(dobs[names[cid]], salt, PEPPER) == h


def test_dob_round_trip_through_the_real_routes(world, pepper_env):
    import numpy as np
    from synapse.callstate.voiceprints import EMBEDDING_DIM, VoicePrints
    _, db, out = world
    w = Writer()
    demo_seed.seed_demo(db, out, env=pepper_env, write_section=w)
    dobs = {e[1]: e[2] for e in w.calls[0][2] if e[0] == "dob"}
    for cid, name, ok in (("C2001", "Ana Demo", True), ("C2002", "Bo Demo (DOB check fails)", False)):
        vecs = {cid: np.eye(EMBEDDING_DIM)[0]}
        with statedb.open_db(db) as conn:  # voice login needs consent on record (an enrolment the demo roster gets from the operator's seed)
            conn.execute("INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES(?,?,?)", (cid, "seed-test", 1.0))
        app = create_app(dispatcher=Disp(), audit_path=str(out) + cid, state_db=db, dob_pepper=PEPPER, voiceprints=VoicePrints(vecs))
        c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        call = c.post("/calls").json()
        h = {"Authorization": f"Bearer {app.state.calls[call['call_id']]['worker_token']}", "X-Caller-Sid": "PA_first"}
        base = f"/calls/{call['call_id']}"
        c.post(f"{base}/caller_joined", json={"sid": "PA_first"}, headers=h)
        r = c.post(f"{base}/voice/verify", json={"customer_id": cid, "embedding": [float(x) for x in vecs[cid]]}, headers=h)
        assert r.json() == {"verified": True}
        r = c.post(f"{base}/dob", json={"dob": dobs[name]}, headers=h)
        assert (r.json().get("verified") is True) == ok


def test_without_a_pepper_dob_stays_null_and_store_dob_is_false(world):
    _, db, out = world
    w = Writer()
    demo_seed.seed_demo(db, out, env=ENV, write_section=w)
    assert all(h is None for _, _, h in dob_rows(db))
    assert ("dob", "Bo Demo (DOB check fails)", "no DOB pepper") in w.calls[0][2]
    with statedb.open_db(db) as c:
        assert demo_seed.store_dob(c, "C2001", "1970-01-01") is False


def test_a_bad_pepper_file_refuses_and_leaves_no_rows(world, pepper_env, tmp_path):
    _, db, out = world
    short = tmp_path / "short"
    short.write_text("tiny")
    short.chmod(0o600)
    for env in ({**ENV, "DOB_PEPPER_FILE": str(short)}, {**ENV, "DOB_PEPPER_FILE": str(tmp_path / "missing")}):
        with pytest.raises(ValueError, match="DOB_PEPPER_FILE"):
            demo_seed.seed_demo(db, out, env=env, write_section=Writer())
    assert not dob_rows(db)


def test_rerun_with_a_pepper_is_idempotent(world, pepper_env):
    _, db, out = world
    w = Writer()
    demo_seed.seed_demo(db, out, env=pepper_env, write_section=w)
    before = dob_rows(db)
    demo_seed.seed_demo(db, out, env=pepper_env, write_section=w)
    assert dob_rows(db) == before and len(w.calls) == 1
    demo_seed.seed_demo(db, out, reset=True, env=pepper_env, write_section=w)
    dobs = {e[1]: e[2] for e in w.calls[1][2] if e[0] == "dob"}
    after = dob_rows(db)
    assert len(after) == 3
    assert _dob_hash(demo_seed.DECOY_DOB, after[1][1], PEPPER) == after[1][2]
    assert _dob_hash(dobs["Bo Demo (DOB check fails)"], after[1][1], PEPPER) != after[1][2]


def test_dob_salt_and_pepper_never_reach_stdout_or_logs(world, pepper_env, capsys, caplog):
    _, db, out = world
    w = Writer()
    caplog.set_level(logging.DEBUG)
    demo_seed.seed_demo(db, out, env=pepper_env, write_section=w)
    seen = capsys.readouterr()
    text = seen.out + seen.err + caplog.text
    dobs = [e[2] for e in w.calls[0][2] if e[0] == "dob"]
    assert dobs and PEPPER not in text and not [d for d in dobs if d in text]
    assert not [r[1].hex() for r in dob_rows(db) if r[1].hex() in text]


def test_seed_callers_dispatches_without_serving(monkeypatch, tmp_path):
    served = []
    monkeypatch.setattr(entry, "serve", lambda *a, **k: served.append(1))
    seen = []
    monkeypatch.setattr(demo_seed, "main", lambda argv: seen.append(argv) or 0)
    assert entry.main(["seed-callers", "--out", "x"]) == 0
    assert seen == [["--out", "x"]] and not served


def test_no_args_still_serves(monkeypatch, tmp_path):
    served = []
    monkeypatch.setattr(entry, "serve", lambda app, **k: served.append(k))
    monkeypatch.setenv("STATE_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("AUDIT_LOG", str(tmp_path / "a.jsonl"))
    entry.main([])
    assert served == [{"host": "127.0.0.1", "port": 8800}]


# real seedfile, real file
def real_run(db, out, **kw):
    demo_seed.seed_demo(db, out, env=ENV, **kw)


def test_real_file_has_callers_block_and_no_output(world, capsys, caplog):
    _, db, out = world
    caplog.set_level(logging.DEBUG)
    real_run(db, out)
    assert oct(os.stat(out).st_mode & 0o777) == "0o600"
    lines = open(out).read().splitlines()
    assert lines[0] == "[callers]" and len(lines) == 1 + 3 * 3 + 4  # id+pin+last4 each, +1 last4 for C2003, +3 dob... see below
    assert all(len(l.split("\t")) == 3 for l in lines[1:])
    secrets_ = [l.split("\t")[2] for l in lines[1:] if l.split("\t")[0] in ("pin", "card-last4")]
    seen = capsys.readouterr()
    assert not [x for x in secrets_ if x in seen.out + seen.err + caplog.text]


def test_other_section_stays_byte_identical_and_reset_rewrites_only_callers(world):
    _, db, out = world
    seedfile.write_section(__import__("pathlib").Path(out), "console", [("user", "admin", "x-fake-secret")])
    console = "[console]\nuser\tadmin\tx-fake-secret\n"
    real_run(db, out)
    first = open(out).read()
    assert first.startswith(console) and "[callers]" in first
    real_run(db, out, reset=True)
    second = open(out).read()
    assert second.startswith(console) and second != first


def test_mode_0644_is_refused_and_db_rolls_back(world):
    _, db, out = world
    open(out, "w").close()
    os.chmod(out, 0o644)
    with pytest.raises(seedfile.SeedFileError):
        real_run(db, out)
    assert not rows(db, "SELECT * FROM customers WHERE id LIKE 'C2%'")
    assert not rows(db, "SELECT * FROM cards WHERE customer_id LIKE 'C2%'")


def test_second_real_run_writes_nothing(world):
    _, db, out = world
    real_run(db, out)
    before, mtime = open(out, "rb").read(), os.stat(out).st_mtime_ns
    real_run(db, out)
    assert open(out, "rb").read() == before and os.stat(out).st_mtime_ns == mtime


def test_removed_callers_section_triggers_reseed(world):
    _, db, out = world
    real_run(db, out)
    first = open(out).read()
    seedfile.remove_section(__import__("pathlib").Path(out), "callers")
    real_run(db, out)
    assert "[callers]" in open(out).read() != first


@pytest.mark.parametrize("argv", [["seed-caller"], ["--help"], ["bogus"], ["seed-callers2", "--out", "x"]])
def test_unknown_args_never_serve_and_exit_2(monkeypatch, capsys, argv):
    served = []
    monkeypatch.setattr(entry, "serve", lambda *a, **k: served.append(1))
    assert entry.main(argv) == 2 and not served
    assert "usage" in capsys.readouterr().err


@pytest.mark.parametrize("argv,code", [(["seed-callers", "--bogus"], 2), (["seed-callers"], 2), (["seed-callers", "--help"], 0)])
def test_seed_callers_bad_flags_or_help_never_serve(monkeypatch, argv, code):
    served = []
    monkeypatch.setattr(entry, "serve", lambda *a, **k: served.append(1))
    with pytest.raises(SystemExit) as e:
        entry.main(argv)
    assert e.value.code == code and not served


def test_reseed_warns_on_stderr_and_first_seed_does_not(world, capsys, monkeypatch):
    _, db, out = world
    monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    argv = ["--out", out, "--db", db]
    assert demo_seed.main(argv) == 0
    first = capsys.readouterr()
    assert first.out == "demo callers seeded\n" and first.err == ""
    assert demo_seed.main(argv + ["--reset"]) == 0
    again = capsys.readouterr()
    assert again.err == demo_seed.RESEED_NOTE + "\n" and "memory service still holds" in again.err
    vals = [l.split("\t")[2] for l in open(out).read().splitlines()[1:]]
    assert not [v for v in vals if v in again.out + again.err + first.out]


def bank(db):
    return {r[0]: (r[1], r[2]) for r in rows(db, "SELECT id,salt,pin_hash FROM customers WHERE id LIKE 'C2%'")}


def test_salts_are_distinct_and_all_change_on_reset(world):
    _, db, out = world
    real_run(db, out)
    a = bank(db)
    real_run(db, out, reset=True)
    b = bank(db)
    assert len(a) == 3 and all(len(s) == 16 for s, _ in a.values())
    assert len({s for s, _ in a.values()}) == 3 and len({s for s, _ in b.values()}) == 3
    assert all(a[i][0] != b[i][0] and a[i][1] != b[i][1] for i in a)


def test_module_never_imports_random():
    import ast
    tree = ast.parse(open(demo_seed.__file__).read())
    names = [n.name.split(".")[0] for x in ast.walk(tree) if isinstance(x, ast.Import) for n in x.names]
    names += [x.module.split(".")[0] for x in ast.walk(tree) if isinstance(x, ast.ImportFrom) and x.module]
    assert "random" not in names


def test_generators_draw_from_secrets(world, monkeypatch):
    _, db, out = world
    real_b, real_t = demo_seed.secrets.randbelow, demo_seed.secrets.token_bytes
    seen = {"randbelow": [], "token_bytes": []}
    monkeypatch.setattr(demo_seed.secrets, "randbelow", lambda n: seen["randbelow"].append(n) or real_b(n))
    monkeypatch.setattr(demo_seed.secrets, "token_bytes", lambda n: seen["token_bytes"].append(n) or real_t(n))
    real_run(db, out)
    assert [n for n in seen["token_bytes"] if n == 16] == [16, 16, 16]  # one salt per customer (seedfile's own temp-name draw is 6 bytes)
    assert seen["randbelow"].count(10000) >= 3 + 4  # 3 PINs and 4 card last4s
    assert sum(1 for n in seen["randbelow"] if n != 10000) == 3  # one DOB day per customer


def test_tls_guard_is_an_allowlist(world):
    _, db, out = world
    for v in ("true", "yes", "2"):
        with pytest.raises(ValueError, match="product posture"):
            demo_seed.seed_demo(db, out, env={**ENV, "SYNAPSE_REQUIRE_TLS": v}, write_section=Writer())
    for v in ("", "0"):
        demo_seed.seed_demo(db, out, env={**ENV, "SYNAPSE_REQUIRE_TLS": v}, write_section=Writer())


def test_reset_clears_stale_c200x_state_only(world):
    _, db, out = world
    real_run(db, out)
    stale = {"voice_consent": "(customer_id, call_id, granted_at)", "dob_failure_log": "(customer_id, call_id, at)",
             "otp": "(customer_id, call_id, expires_at)", "voice_optout": "(customer_id, status, at)"}
    with statedb.open_db(db) as c:
        for t, cols in stale.items():
            for cid in ("C2002", "C1001"):
                c.execute(f"INSERT INTO {t}{cols} VALUES(?,?,?)", (cid, f"x-{cid}", 1.0))  # a call per customer: one live code per call
        c.executemany("INSERT INTO call_tries(customer_id, call_id) VALUES(?, 'x')", [("C2002",), ("C1001",)])
    real_run(db, out, reset=True)
    for t in (*stale, "call_tries"):
        assert [r[0] for r in rows(db, f"SELECT customer_id FROM {t}")] == ["C1001"], t


def test_seeded_callers_carry_their_demo_contact(world):
    _, db, out = world
    demo_seed.seed_demo(db, out, env=ENV, write_section=Writer())
    assert dict(rows(db, "SELECT id, contact FROM customers WHERE id LIKE 'C2%'")) == {k: demo_seed.DEMO_CONTACTS[k] for k in demo_seed.BASE_IDS}


def test_reset_clears_card_orders_for_demo_customers_only(world):
    _, db, out = world
    demo_seed.seed_demo(db, out, env=ENV, write_section=Writer())
    with statedb.open_db(db) as c:  # a replacement ordered before the reseed reuses the same card id
        c.executemany("INSERT INTO card_orders(card_id, customer_id) VALUES(?,?)", [("CARD-2001-A", "C2001"), ("CARD-2003-B", "C2003"), ("CARD-1001-A", "C1001")])
    demo_seed.seed_demo(db, out, reset=True, env=ENV, write_section=Writer())
    assert rows(db, "SELECT customer_id FROM card_orders") == [("C1001",)]


def entries_of(out):
    return seedfile.read_section(__import__("pathlib").Path(out), "callers")


def bank_rows(db, ids):
    q = ",".join("?" * len(ids))
    with statedb.open_db(db) as c:
        return (c.execute(f"SELECT * FROM customers WHERE id IN ({q}) ORDER BY id", ids).fetchall(),
                c.execute(f"SELECT * FROM cards WHERE customer_id IN ({q}) ORDER BY card_id", ids).fetchall())


FRESH = ("C2004", "C2005", "C2006")


def test_add_seeds_only_missing_callers_and_keeps_existing_rows_and_entries(world):
    app, db, out = world
    real_run(db, out)
    with statedb.open_db(db) as c:  # a used base caller: frozen card and an order, which --add must leave alone
        c.execute("UPDATE cards SET status='frozen' WHERE card_id='CARD-2001-A'")
        c.execute("INSERT INTO card_orders(card_id, customer_id) VALUES('CARD-2001-A','C2001')")
    before_rows, before_entries = bank_rows(db, demo_seed.BASE_IDS), entries_of(out)
    assert demo_seed.seed_demo(db, out, add=True, env=ENV) is False
    assert bank_rows(db, demo_seed.BASE_IDS) == before_rows and rows(db, "SELECT customer_id FROM card_orders") == [("C2001",)]
    after = entries_of(out)
    assert after[:len(before_entries)] == before_entries
    cr = creds(after[len(before_entries):])
    assert set(cr) == {"Dee Demo", "Eli Demo", "Fay Demo"} and [len(v["card-last4"]) for v in cr.values()] == [1, 1, 2]
    assert dict(rows(db, "SELECT customer_id, COUNT(*) FROM cards WHERE customer_id IN ('C2004','C2005','C2006') GROUP BY 1")) == {"C2004": 1, "C2005": 1, "C2006": 2}
    assert dict(rows(db, "SELECT id, contact FROM customers WHERE id IN ('C2004','C2005','C2006')")) == {
        "C2004": "+44 7700 900204", "C2005": "+44 7700 900205", "C2006": "+44 7700 900206"}
    for v in cr.values():
        for l4 in v["card-last4"]:
            assert verify(app, v["customer-id"][0], v["pin"][0], l4) == 200


def test_second_add_is_a_noop_and_add_never_replaces(world):
    _, db, out = world
    real_run(db, out, add=True)  # an empty bank: --add seeds all six
    assert len(bank_rows(db, demo_seed.IDS)[0]) == 6
    before, mtime = open(out, "rb").read(), os.stat(out).st_mtime_ns
    real_run(db, out, add=True)
    assert open(out, "rb").read() == before and os.stat(out).st_mtime_ns == mtime


def test_reset_keeps_fresh_callers_rows_and_entries_and_all_resets_them(world):
    _, db, out = world
    real_run(db, out)
    real_run(db, out, add=True)
    fresh_rows = bank_rows(db, FRESH)
    fresh_entries = [e for e in entries_of(out) if e[1] in ("Dee Demo", "Eli Demo", "Fay Demo")]
    real_run(db, out, reset=True)
    assert bank_rows(db, FRESH) == fresh_rows
    assert [e for e in entries_of(out) if e[1] in ("Dee Demo", "Eli Demo", "Fay Demo")] == fresh_entries
    assert len(entries_of(out)) == 3 * 3 + 4 + 3 * 3 + 4  # each caller once: no duplicated or lost labels
    real_run(db, out, reset=True, all_ids=True)
    assert bank_rows(db, FRESH)[0] != fresh_rows[0] and len(entries_of(out)) == 26


@pytest.mark.parametrize("flags", [["--add", "--reset"], ["--add", "--all"], ["--all"]])
def test_add_refuses_reset_or_all_and_all_needs_reset(flags, tmp_path):
    with pytest.raises(SystemExit) as e:
        demo_seed.main(["--out", str(tmp_path / "o")] + flags)
    assert e.value.code == 2


def test_all_without_reset_refuses_and_keeps_base_rows(world):
    _, db, out = world
    real_run(db, out)
    before = bank_rows(db, demo_seed.BASE_IDS)
    with pytest.raises(ValueError, match="--all needs --reset"):
        real_run(db, out, all_ids=True)
    assert bank_rows(db, demo_seed.BASE_IDS) == before


def active_refs(db):
    return dict(rows(db, "SELECT customer_id, ref FROM customer_refs WHERE status='active'"))


def test_the_seed_fills_the_ref_store_and_a_reset_tombstones_the_replaced_callers(world):
    _, db, out = world
    demo_seed.seed_demo(db, out, env=ENV, write_section=Writer())
    first = active_refs(db)
    assert {"C1001", "C1002", "C2001", "C2002", "C2003"} <= set(first)
    assert rows(db, "SELECT display_name FROM customer_refs WHERE customer_id='C2001'") == [("Ana Demo",)]
    demo_seed.seed_demo(db, out, reset=True, env=ENV, write_section=Writer())
    again = active_refs(db)
    assert again["C1001"] == first["C1001"] and again["C2001"] != first["C2001"]  # a replaced caller is a new person
    assert rows(db, f"SELECT customer_id, status FROM customer_refs WHERE ref='{first['C2001']}'") == [(None, "erased")]


def test_a_restart_keeps_the_refs_and_never_backfills(tmp_path):  # the store is the source of truth: an old bank is wiped, not migrated
    db, out = str(tmp_path / "state.db"), str(tmp_path / "seed.env")
    create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), state_db=db)
    demo_seed.seed_demo(db, out, env=ENV, write_section=Writer())
    before = active_refs(db)
    create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), state_db=db)
    assert active_refs(db) == before
    with statedb.open_db(db) as c:
        c.execute("DELETE FROM customer_refs WHERE customer_id='C2001'")
    create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), state_db=db)
    assert "C2001" not in active_refs(db)


def test_add_customer_makes_a_callable_customer_with_a_ref(world):
    app, db, out = world
    cid = demo_seed.add_customer(db, out, "Gus Demo", env=ENV)
    assert cid == "C3001" and demo_seed.add_customer(db, out, "Hal Demo", env=ENV) == "C3002"
    v = creds(entries_of(out))["Gus Demo"]
    assert v["customer-id"] == ["C3001"] and verify(app, cid, v["pin"][0], v["card-last4"][0]) == 200
    assert rows(db, "SELECT display_name, status FROM customer_refs WHERE customer_id='C3001'") == [("Gus Demo", "active")]


@pytest.mark.parametrize("env,name,match", [({}, "Gus Demo", "SYNAPSE_DEMO_SEED=1"), ({**ENV, "SYNAPSE_REQUIRE_TLS": "1"}, "Gus Demo", "product posture"),
                                            (ENV, "gus", "capital"), (ENV, "Gus 4821", "capital"), (ENV, "Ana Demo", "already exists")])
def test_add_customer_refuses_and_writes_nothing(world, env, name, match):
    _, db, out = world
    w = Writer()
    with pytest.raises(ValueError, match=match):
        demo_seed.add_customer(db, out, name, env=env, write_section=w)
    assert not w.calls and not rows(db, "SELECT * FROM customers WHERE id LIKE 'C3%'")


def test_add_customer_cli_dispatches_without_serving(monkeypatch, tmp_path, capsys):
    seen = {}
    monkeypatch.setattr(demo_seed, "add_customer", lambda db, out, name: seen.update(name=name) or "C3001")
    monkeypatch.setattr(entry, "serve", lambda *a, **k: pytest.fail("served"))
    assert entry.main(["add-customer", "--name", "Gus Demo", "--out", str(tmp_path / "s.env")]) == 0
    assert seen == {"name": "Gus Demo"} and "C3001" in capsys.readouterr().out


def test_grant_seed_consent_adds_each_enrolled_caller_once_under_the_write_lock(world):
    _, db, out = world
    demo_seed.seed_demo(db, out, env=ENV, write_section=Writer())

    class Prints:
        def has(self, cid):
            return cid in ("C2001", "C2003")
    assert demo_seed.grant_seed_consent(db, Prints()) == 2
    assert demo_seed.grant_seed_consent(db, Prints()) == 0  # a rerun grants nothing twice
    with statedb.open_db(db) as c:
        rows = c.execute("SELECT customer_id, call_id FROM voice_consent ORDER BY customer_id").fetchall()
    assert [tuple(r) for r in rows] == [("C2001", "seed"), ("C2003", "seed")]


def test_wipe_store_drops_every_table_and_counts_read_through_the_tools_connection(tmp_path, monkeypatch):
    from synapse.callstate import pgconn
    from synapse.callstate.demo_seed import demo_counts, wipe_store
    monkeypatch.delenv("STORE_BACKEND", raising=False)
    db = str(tmp_path / "state.db")
    c = pgconn.tool_conn(db)
    c.execute("CREATE TABLE cards(id TEXT, customer_id TEXT, last4 TEXT, kind TEXT, status TEXT)")
    c.execute("CREATE TABLE card_orders(order_id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT)")
    c.execute("INSERT INTO cards VALUES('c','C2001','1111','debit','active')")
    c.close()
    assert demo_counts(db) == {"cards": [("C2001", "active", 1)], "card_orders": []}
    with pytest.raises(ValueError):
        wipe_store(db, env={})
    wipe_store(db, env={"SYNAPSE_DEMO_SEED": "1"})
    c = pgconn.tool_conn(db)
    assert pgconn.tables(c) - {"sqlite_sequence"} == set()
    c.close()


def test_bank_count_prints_the_customers(world, capsys):
    app, db, out = world
    assert demo_seed.bank_count_main(["--db", db]) == 0
    assert capsys.readouterr().out.strip() == str(len(rows(db, "SELECT id FROM customers")))
