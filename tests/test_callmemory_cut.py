from synapse.callmemory import MAX_ITEMS, MAX_KEY, MAX_VALUE, RECALL_ITEM_MAX, CallMemory


def test_over_long_entries_are_cut_not_refused():
    m = CallMemory(facts={"k" * 90: "v" * 500}, done=["d" * 900] * 30, pending=["p" * 900], recall=["r" * 900])
    assert list(m.facts) == ["k" * MAX_KEY] and len(m.facts["k" * MAX_KEY]) == MAX_VALUE
    assert len(m.done) == MAX_ITEMS and len(m.done[0]) == MAX_VALUE and len(m.pending[0]) == MAX_VALUE
    assert len(m.recall[0]) == RECALL_ITEM_MAX


def test_too_many_facts_keep_the_newest():
    m = CallMemory(facts={f"k{i}": "v" for i in range(MAX_ITEMS + 5)})
    assert len(m.facts) == MAX_ITEMS and "k24" in m.facts and "k0" not in m.facts
