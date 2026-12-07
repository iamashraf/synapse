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


def test_open_dispute_is_refused_for_every_caller(env):
    c, _, _ = env
    call = ready(c)
    assert post(c, call, "open_dispute", txn="txn-2", reason="x").json()["detail"] == "not available"  # no list first
    post(c, call, "list_transactions")
    for _ in range(5):
        r = post(c, call, "open_dispute", txn="txn-2", reason="not mine")
        assert r.status_code == 403 and r.json()["detail"] == "not available"
    assert c.app.state.bank.execute("SELECT COUNT(*) FROM disputes").fetchone()[0] == 0


def orders(c):
    return c.app.state.bank.execute("SELECT card_id, customer_id FROM card_orders").fetchall()


def refused(r, reason="not confirmed"):
    return r.status_code == 403 and r.json()["detail"] == reason


def asked_and_confirmed(c, call, card="card-1"):
    r = post(c, call, "request_order_card", card=card)
    assert r.status_code == 200 and r.json()["kind"] == "debit" and r.json()["last4"] == "1111"
    assert post(c, call, "confirm_order_card", card=card).json() == {"confirmed": True}


def test_order_card_runs_once_on_the_recorded_yes(env):
    c, _, _ = env
    call = ready(c)
    asked_and_confirmed(c, call)
    r = post(c, call, "order_card", card="card-1")
    assert r.status_code == 200 and r.json() == {"card": "card-1", "ordered": True}
    assert orders(c) == [("CARD-1001-A", "C1001")]


def test_list_cards_ordered_flag_follows_a_confirmed_order(env):
    c, _, _ = env
    call = ready(c)
    flags = lambda: {x["card"]: x["ordered"] for x in post(c, call, "list_cards").json()["cards"]}
    assert flags() == {"card-1": False, "card-2": False}
    asked_and_confirmed(c, call)
    assert post(c, call, "order_card", card="card-1").status_code == 200
    assert flags() == {"card-1": True, "card-2": False}


def test_order_card_with_no_prior_step_is_refused(env):
    c, _, _ = env
    call = ready(c)
    assert refused(post(c, call, "order_card", card="card-1"))
    assert refused(post(c, call, "confirm_order_card", card="card-1"), "no pending order for this card")
    post(c, call, "request_order_card", card="card-1")
    assert refused(post(c, call, "order_card", card="card-1"))  # asked but not confirmed
    assert orders(c) == []


def test_order_card_replay_and_five_posts_write_one_row(env):
    c, _, _ = env
    call = ready(c)
    asked_and_confirmed(c, call)
    codes = [post(c, call, "order_card", card="card-1").status_code for _ in range(5)]
    assert codes == [200, 403, 403, 403, 403] and len(orders(c)) == 1
    assert refused(post(c, call, "request_order_card", card="card-1"), "already ordered")  # one open order per card
    assert refused(post(c, call, "confirm_order_card", card="card-1"), "no pending order for this card")
    assert len(orders(c)) == 1


def test_a_yes_for_one_card_or_action_does_not_authorise_another(env):
    c, _, _ = env
    call = ready(c)
    asked_and_confirmed(c, call)
    assert refused(post(c, call, "order_card", card="card-2"))  # another card of the same caller
    assert refused(post(c, call, "freeze_card", card="card-1"))  # the order's yes is not a freeze's
    assert c.app.state.bank.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone()[0] == "active"
    assert orders(c) == []


def test_a_freeze_yes_does_not_authorise_an_order(env):
    c, _, _ = env
    call = ready(c)
    assert post(c, call, "request_freeze", card="card-1").status_code == 200
    assert refused(post(c, call, "confirm_order_card", card="card-1"), "not in this step")  # the freeze's confirm step waits
    assert post(c, call, "confirm_freeze", card="card-1").status_code == 200
    assert refused(post(c, call, "order_card", card="card-1"))
    assert orders(c) == []


def test_a_yes_on_one_call_does_not_authorise_another_call(env):
    c, _, _ = env
    a, b = ready(c), ready(c)  # the same customer: the same bank card behind card-1
    asked_and_confirmed(c, a)
    assert refused(post(c, b, "order_card", card="card-1"))
    assert orders(c) == []


def test_a_yes_lapses_after_the_window(env):
    c, _, _ = env
    call = ready(c)
    asked_and_confirmed(c, call)
    c.app.state.calls[call["call_id"]]["pending"]["confirmed_at"] -= 121
    assert refused(post(c, call, "order_card", card="card-1"))
    assert orders(c) == []


def test_order_refused_at_voice_tier(env):
    c, _, _ = env
    call = ready(c)
    c.app.state.calls[call["call_id"]]["record"].tier = "voice_verified"
    for name in ("request_order_card", "confirm_order_card", "order_card"):
        assert refused(post(c, call, name, card="card-1"), "tier too low")
    assert orders(c) == []


def test_order_refused_for_a_card_not_active_or_frozen_and_for_another_customers_card(env):
    c, _, _ = env
    call = ready(c)
    with c.app.state.lock, c.app.state.store.tx():
        c.app.state.bank.execute("UPDATE cards SET status='closed' WHERE card_id='CARD-1001-A'")
    assert refused(post(c, call, "request_order_card", card="card-1"), "card not eligible")
    for card in ("CARD-1002-A", ""):
        assert post(c, call, "request_order_card", card=card).status_code == 403
    assert orders(c) == []


def test_actions_audited_by_name(env):
    c, _, audit = env
    call = ready(c)
    post(c, call, "get_balance")
    assert '"get_balance"' in audit.read_text()
