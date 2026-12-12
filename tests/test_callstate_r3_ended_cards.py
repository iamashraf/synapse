"""callstate-4:M3: loading ended calls makes no per-row cards query; a live call still gets its card handles."""
from test_callstate_ended import call, ended
from synapse.callstate.store import Store


def test_ended_calls_skip_the_cards_query(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    s.conn.execute("CREATE TABLE IF NOT EXISTS cards(card_id TEXT, customer_id TEXT)")
    s.conn.execute("INSERT INTO cards VALUES('k1', 'C1001'), ('k2', 'C1001')")
    with s.tx():
        s.save_call(call("live", customer_id="C1001"))
        s.save_call(ended("gone", customer_id="C1001"))
    queries = []
    real = s.conn.execute
    s.conn.execute = lambda sql, *a: queries.append(sql) or real(sql, *a)
    assert s.get_ended("gone")["handles"] == {}
    assert not [q for q in queries if "FROM cards" in q]
    assert s.load_calls()["live"]["handles"] == {"card-1": "k1", "card-2": "k2"}
