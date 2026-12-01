# Memory retention sweep: do it by hand

These steps check the 90-day expiry and the 50-fact cap from the code and the tests, then read the live store's counts. All read only. Run from the main checkout. The runbook is [docs/runbooks/memory.md](../../docs/runbooks/memory.md).

## Steps

1. Run `.venv/bin/python -c "from synapse.memory.app import FACT_TTL, FACTS_PER_CUSTOMER; print(FACT_TTL.days, FACTS_PER_CUSTOMER)"`. Expect `90 50`.
2. Run `.venv/bin/python -m pytest -v tests/test_memory_erasure.py::test_fact_expires_after_90_days tests/test_memory_erasure.py::test_expired_fact_is_not_served_before_the_sweep tests/test_memory_erasure.py::test_tombstone_survives_sweep tests/test_memory_layers.py::test_fact_cap_drops_oldest_within_a_tier tests/test_memory_layers.py::test_weak_tier_adds_cannot_push_out_strong_facts`. Expect `5 passed`.
3. Run `sqlite3 -readonly -header -column results/stack/memory/memory.db "select count(*) as facts, count(distinct customer_id) as customers from fact_map; select ifnull(max(n), 0) as most_for_one_customer from (select count(*) n from fact_map group by customer_id);"`. Expect a count of facts and customers, and a most-for-one-customer of at most 50.
4. Run `grep memory.retention results/stack/memory/audit.jsonl | tail -3`. Expect rows like `{"action": "memory.retention", "count": N}`, or nothing when no fact has expired yet.

## Reset

Nothing changed.
