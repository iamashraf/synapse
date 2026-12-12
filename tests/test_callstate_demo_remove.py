"""Throwaway demo customers: add-customer's contact and marker, and remove-customer with every refusal."""
import statedb

import pytest

from synapse.audit.chain import AuditUnavailable, Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.verify import verify_dir
from synapse.callstate import __main__ as entry
from synapse.callstate import demo_remove, demo_seed, pgconn
from synapse.callstate.otp_sender import DEMO_CONTACTS, DemoPhoneSender, SendFailed
from synapse.callstate.store import Store
from test_callstate_demo_seed import ENV, entries_of, rows, world  # noqa: F401  (world is a fixture)


@pytest.fixture
def chain(tmp_path):
    keygen(tmp_path / "keys")
    c = Chain("demo-admin", tmp_path / "chain", KeyRing(tmp_path / "keys"))
    yield c
    c.close()


class Memory:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, cid):
        self.calls.append(cid)
        if self.fail:
            raise OSError("memory down")
        return 3


class Prints:
    def __init__(self):
        self.deleted = []

    def delete(self, cid):
        self.deleted.append(cid)
        return True


def add(db, out, name="Gus Demo"):
    return demo_seed.add_customer(db, out, name, env=ENV)


def give_history(db, cid, call_id, state="ended"):
    """One call with an event and typed text, plus a row in each customer-keyed table the test bank has."""
    with statedb.open_db(db) as c:
        c.execute("INSERT INTO calls(id, state, customer_id, record, transcript) VALUES(?,?,?,'{}','[]')", (call_id, state, cid))
        c.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,'{}')", (call_id, "t", "call.started"))
        c.execute("INSERT INTO chat_inbound(call_id, text, ts) VALUES(?,?,?)", (call_id, "I lost my debit card.", "t"))
        c.execute("INSERT INTO otp(call_id, customer_id) VALUES(?,?)", (call_id, cid))
        c.execute("INSERT INTO card_orders(card_id, customer_id) VALUES(?,?)", (f"CARD-x-{call_id}", cid))  # one order per card
        c.execute("INSERT INTO voice_consent(customer_id, call_id) VALUES(?,?)", (cid, call_id))
        c.execute("INSERT INTO dob_failure_log(customer_id, call_id) VALUES(?,?)", (cid, call_id))


def snapshot(db):
    with statedb.open_db(db) as c:
        tables = [t for t in pgconn.tables(c) if not t.startswith("sqlite_")]
        return {t: sorted(map(repr, c.execute(f"SELECT * FROM {t}").fetchall())) for t in tables}


def remove(db, out, cid, chain, **kw):
    kw.setdefault("memory_delete", Memory())
    kw.setdefault("env", ENV)
    return demo_remove.remove_customer(db, out, cid, chain=chain, **kw)


# ---- add-customer ----

def test_added_customer_has_a_reserved_contact_the_demo_sender_accepts_and_a_marker(world):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    [(contact, mark)] = rows(db, f"SELECT contact, added_demo FROM customers WHERE id='{cid}'")
    assert contact.startswith("+44 7700 900") and contact not in DEMO_CONTACTS.values() and mark == 1
    DemoPhoneSender().send("call-1", contact, "123456")
    assert rows(db, "SELECT COUNT(*) FROM customers WHERE added_demo=1") == [(1,)]  # nobody else is marked


def test_added_contacts_stay_inside_the_reserved_block():
    for n in (3001, 3700, 3701, 3999):
        DemoPhoneSender().send("call-1", demo_seed.added_contact(f"C{n}"), "123456")


@pytest.mark.parametrize("contact", ["+44 7700 900299", "+44 7700 901000", "+44 7700 900301 ", "+447700900301",
                                     "+44 7700 800301", "07700 900301", "+44 7911 123456"])
def test_demo_sender_still_refuses_everything_else(contact):
    with pytest.raises(SendFailed):
        DemoPhoneSender().send("call-1", contact, "123456")


# ---- remove-customer ----

def test_remove_deletes_everything_of_that_customer_only(world, chain, tmp_path):  # noqa: F811
    _, db, out = world
    keep = add(db, out, "Hal Demo")
    give_history(db, keep, "a" * 32)
    before, before_seed = snapshot(db), entries_of(out)
    cid = add(db, out)
    give_history(db, cid, "b" * 32)
    [(ref,)] = rows(db, f"SELECT ref FROM customer_refs WHERE customer_id='{cid}'")
    memory, prints = Memory(), Prints()
    remove(db, out, cid, chain, memory_delete=memory, voiceprints=prints)
    assert memory.calls == [cid] and prints.deleted == [cid]
    after = snapshot(db)
    assert rows(db, f"SELECT status, customer_id, display_name FROM customer_refs WHERE ref='{ref}'") == [("erased", None, None)]
    assert rows(db, "SELECT id FROM removed_customers") == [(cid,)]
    for table, old in before.items():
        extra = [r for r in after[table] if r not in old]
        assert set(old) <= set(after[table]), table  # nothing of anyone else went
        assert not extra or table in ("customer_refs", "removed_customers"), (table, extra)  # the tombstone and the retired id
    assert entries_of(out) == before_seed
    chain.close()
    assert verify_dir(chain.log_dir, chain.keys).ok
    text = "".join(f.read_text() for f in chain.log_dir.glob("audit-*.jsonl"))
    assert text.count('"demo.remove_customer"') == 2 and ref in text and cid not in text


def test_remove_deletes_the_graph_engine_checkpoints_of_the_customers_calls(world, chain):  # noqa: F811
    _, db, out = world
    cid, other = add(db, out), add(db, out, "Hal Demo")
    give_history(db, cid, "b" * 32)
    give_history(db, other, "c" * 32)
    with statedb.open_db(db) as c:  # the saver's tables key by thread_id (<call> and <call>/<hop>), not by call_id
        for t in ("checkpoints", "checkpoint_writes", "checkpoint_blobs"):
            c.execute(f"CREATE TABLE {t}(thread_id TEXT)")
            c.executemany(f"INSERT INTO {t} VALUES(?)", [("b" * 32,), ("b" * 32 + "/1",), ("c" * 32,)])
    remove(db, out, cid, chain)
    for t in ("checkpoints", "checkpoint_writes", "checkpoint_blobs"):
        assert rows(db, f"SELECT thread_id FROM {t}") == [("c" * 32,)], t


def test_a_removed_id_is_not_given_out_again(world, chain):  # noqa: F811
    _, db, out = world
    first = add(db, out)
    remove(db, out, first, chain)
    assert add(db, out, "Hal Demo") != first


def refused(db, out, cid, chain, match, **kw):
    memory = kw.setdefault("memory_delete", Memory())
    before, seed = snapshot(db), entries_of(out)
    with pytest.raises(ValueError, match=match):
        remove(db, out, cid, chain, **kw)
    assert snapshot(db) == before and entries_of(out) == seed
    return memory


@pytest.mark.parametrize("cid", sorted(DEMO_CONTACTS))
def test_remove_refuses_every_planned_customer_even_when_marked(world, chain, cid):  # noqa: F811
    _, db, out = world
    demo_seed.seed_demo(db, out, env=ENV)
    demo_seed.seed_demo(db, out, add=True, env=ENV)
    with statedb.open_db(db) as c:
        c.execute("UPDATE customers SET added_demo=1")
    assert refused(db, out, cid, chain, "demo plan").calls == []


def test_remove_refuses_an_unmarked_customer_whatever_its_id(world, chain):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    with statedb.open_db(db) as c:
        c.execute("UPDATE customers SET added_demo=NULL")  # as the C3xxx made before the marker
    assert refused(db, out, cid, chain, "not made by add-customer").calls == []


@pytest.mark.parametrize("cid", ["C3999", "x' OR 1=1 --", ""])
def test_remove_refuses_an_unknown_id(world, chain, cid):  # noqa: F811
    _, db, out = world
    add(db, out)
    assert refused(db, out, cid, chain, "not made by add-customer").calls == []


@pytest.mark.parametrize("env,match", [({}, "SYNAPSE_DEMO_SEED=1"), ({**ENV, "SYNAPSE_REQUIRE_TLS": "1"}, "product posture")])
def test_remove_refuses_without_the_flag_and_in_the_product_posture(world, chain, env, match):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    assert refused(db, out, cid, chain, match, env=env).calls == []


def test_remove_refuses_while_a_call_is_live(world, chain):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    give_history(db, cid, "c" * 32, state="verified")
    assert refused(db, out, cid, chain, "live call").calls == []


def test_a_memory_failure_deletes_nothing_and_is_audited(world, chain):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    prints = Prints()
    refused(db, out, cid, chain, "memory", memory_delete=Memory(fail=True), voiceprints=prints)
    assert prints.deleted == []
    chain.close()
    assert '"decision":"error"' in "".join(f.read_text() for f in chain.log_dir.glob("audit-*.jsonl"))


def test_remove_refuses_when_the_audit_chain_has_another_writer(world, chain, tmp_path):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    other = Chain("demo-admin", chain.log_dir, chain.keys)
    other.open()
    try:
        assert refused(db, out, cid, chain, "audit").calls == []
    finally:
        other.close()


def test_remove_cli_refuses_without_an_audit_chain(world, monkeypatch, capsys):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    monkeypatch.delenv("AUDIT_DIR", raising=False)
    monkeypatch.delenv("AUDIT_KEY_DIR", raising=False)
    monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    monkeypatch.setattr(entry, "serve", lambda *a, **k: pytest.fail("served"))
    assert entry.main(["remove-customer", "--id", cid, "--out", out, "--db", db]) == 1
    assert "AUDIT_DIR" in capsys.readouterr().err and rows(db, f"SELECT COUNT(*) FROM customers WHERE id='{cid}'") == [(1,)]


def test_remove_cli_removes(world, monkeypatch, tmp_path, capsys):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    keygen(tmp_path / "k")
    for var, value in (("AUDIT_DIR", tmp_path / "audit"), ("AUDIT_KEY_DIR", tmp_path / "k"), ("SYNAPSE_DEMO_SEED", "1")):
        monkeypatch.setenv(var, str(value))
    monkeypatch.delenv("VOICEPRINT_SEED", raising=False)
    monkeypatch.setattr(demo_remove, "http_memory_delete", lambda: Memory())
    assert entry.main(["remove-customer", "--id", cid, "--out", out, "--db", db]) == 0
    assert cid in capsys.readouterr().out and rows(db, f"SELECT COUNT(*) FROM customers WHERE id='{cid}'") == [(0,)]
    assert verify_dir(tmp_path / "audit" / "demo-admin", KeyRing(tmp_path / "k")).ok


def test_no_http_route_removes_a_customer(world):  # noqa: F811
    app, _, _ = world
    assert not [r.path for r in app.routes if "remove" in getattr(r, "path", "")]


# ---- another customer's rows inside the removed customer's call ----

def test_rows_of_another_customer_logged_under_the_removed_customers_call_stay(world, chain):  # noqa: F811
    _, db, out = world
    cid, call = add(db, out), "d" * 32
    give_history(db, cid, call)
    with statedb.open_db(db) as c:  # the call typed C2001's id: its failures and tries belong to C2001's lockout
        c.execute("INSERT INTO dob_failure_log(customer_id, call_id) VALUES('C2001',?)", (call,))
        c.execute("INSERT INTO otp(call_id, customer_id, used) VALUES(?,'C2001',1)", (call,))  # used: one live code per call
        c.execute("INSERT INTO call_tries(call_id, customer_id) VALUES(?,'C2001')", (call,))
        c.execute("INSERT INTO dob_failure_log(customer_id, call_id) VALUES(NULL,?)", (call,))  # an unknown typed id: nobody's
    remove(db, out, cid, chain)
    for table in ("dob_failure_log", "otp", "call_tries"):
        assert rows(db, f"SELECT customer_id FROM {table}") == [("C2001",)], table


# ---- the audit chain fails part way ----

class Dies:
    """Writes the attempt row, then the chain is unavailable."""

    def __init__(self, chain):
        self.chain, self.writes = chain, 0

    def open(self):
        self.chain.open()

    def write(self, event):
        self.writes += 1
        if self.writes > 1:
            raise AuditUnavailable("OSError")
        self.chain.write(event)

    def close(self):
        self.chain.close()


def test_a_lost_outcome_row_after_the_removal_says_the_removal_is_done(world, chain):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    with pytest.raises(demo_remove.RemovedUnaudited, match="removed.*outcome row is missing"):
        remove(db, out, cid, Dies(chain))
    assert rows(db, f"SELECT COUNT(*) FROM customers WHERE id='{cid}'") == [(0,)]
    assert cid not in repr(entries_of(out))


def test_a_lost_outcome_row_does_not_hide_the_step_that_failed(world, chain):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    with pytest.raises(ValueError, match="memory step.*outcome row is missing"):
        remove(db, out, cid, Dies(chain), memory_delete=Memory(fail=True))
    assert rows(db, f"SELECT COUNT(*) FROM customers WHERE id='{cid}'") == [(1,)]


@pytest.mark.parametrize("fails", ["write", "close"])
def test_remove_cli_exits_3_when_removed_but_the_chain_failed(world, monkeypatch, tmp_path, capsys, fails):  # noqa: F811
    _, db, out = world
    cid = add(db, out)
    keygen(tmp_path / "k")
    for var, value in (("AUDIT_DIR", tmp_path / "audit"), ("AUDIT_KEY_DIR", tmp_path / "k"), ("SYNAPSE_DEMO_SEED", "1")):
        monkeypatch.setenv(var, str(value))
    monkeypatch.delenv("VOICEPRINT_SEED", raising=False)
    monkeypatch.setattr(demo_remove, "http_memory_delete", lambda: Memory())
    real_write, real_close = Chain.write, Chain.close
    if fails == "write":
        def write(self, event):
            if event.kind == "outcome":
                raise AuditUnavailable("OSError")
            return real_write(self, event)
        monkeypatch.setattr(Chain, "write", write)
    else:
        def close(self):
            real_close(self)
            raise OSError("sync failed")
        monkeypatch.setattr(Chain, "close", close)
    assert entry.main(["remove-customer", "--id", cid, "--out", out, "--db", db]) == (3 if fails == "write" else 0)
    said = capsys.readouterr()
    assert rows(db, f"SELECT COUNT(*) FROM customers WHERE id='{cid}'") == [(0,)]
    assert ("outcome row is missing" in said.err) if fails == "write" else ("removed" in said.out and "did not close" in said.err)
