"""The account and card actions: balance and transactions (reads), a dispute and a replacement card (state-changing)."""
from test_callstate import env, mk, to_specialist, verify, worker  # noqa: F401


def post(c, call, name, **body):
    return c.post(f"/calls/{call['call_id']}/action/{name}", json=body, headers=worker(call))


def ready(c):
    call = mk(c)
    assert verify(c, call).status_code == 200
    to_specialist(c, call)
    return call


def test_balance_and_transactions_are_the_callers_own(env):
    c, _, _ = env
    call = ready(c)
    assert post(c, call, "get_balance").json() == {"balance": "1,250.40"}
    txns = post(c, call, "list_transactions").json()["transactions"]
    assert [t["txn"] for t in txns] == ["txn-1", "txn-2", "txn-3"] and all(t["description"] for t in txns)


def test_reads_refused_unverified(env):
    c, _, _ = env
    call = mk(c)
    assert post(c, call, "get_balance").status_code == 403 and post(c, call, "list_transactions").status_code == 403


def test_open_dispute_records_one_dispute_for_a_listed_transaction(env):
    c, _, _ = env
    call = ready(c)
    post(c, call, "list_transactions")
    r = post(c, call, "open_dispute", txn="txn-2", reason="not mine")
    assert r.status_code == 200 and r.json()["disputed"] == "txn-2"
    assert c.app.state.bank.execute("SELECT customer_id, reason FROM disputes").fetchall() == [("C1001", "not mine")]


def test_open_dispute_refuses_a_transaction_not_listed_or_not_owned(env):
    c, _, _ = env
    call = ready(c)
    assert post(c, call, "open_dispute", txn="txn-1", reason="x").status_code == 403  # not listed in this call yet
    post(c, call, "list_transactions")
    assert post(c, call, "open_dispute", txn="TXN-2001", reason="x").status_code == 403  # the bank's own id, another customer's
    assert c.app.state.bank.execute("SELECT COUNT(*) FROM disputes").fetchone()[0] == 0


def test_order_card_records_one_order_for_an_owned_card(env):
    c, _, _ = env
    call = ready(c)
    r = post(c, call, "order_card", card="card-1")
    assert r.status_code == 200 and r.json()["card"] == "card-1"
    assert c.app.state.bank.execute("SELECT card_id, customer_id FROM card_orders").fetchall() == [("CARD-1001-A", "C1001")]
    assert post(c, call, "order_card", card="CARD-1002-A").status_code == 403 and post(c, call, "order_card", card="").status_code == 403


def test_actions_audited_by_name(env):
    c, _, audit = env
    call = ready(c)
    post(c, call, "get_balance")
    assert '"get_balance"' in audit.read_text()
