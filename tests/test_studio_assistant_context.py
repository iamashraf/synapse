"""What a builder chat counts against the session cap: a cache simulator behind the real request proxy, and a canned six-turn chat."""
from assistant_chat_sim import EXPECTED_STATUSES, CacheSim, canned_chat
from test_studio_assistant_worker import env  # noqa: F401 (fixture)

RECORDED = {"baseline": 186_731}  # the canned chat under static caching, input + output counted; the live chat measured about 230k


def scaled(total: int) -> int:
    """A total normalised to the measured live chat, so a target tests the layers and not the simulator's calibration."""
    return total * 230_000 // RECORDED["baseline"]


def test_every_request_has_at_most_four_breakpoints(env):  # noqa: F811
    run = canned_chat(env, "static")
    assert run.requests and all(len(CacheSim.marks_of(r)) <= 4 for r in run.requests)


def test_the_canned_chat_stages_what_the_script_says(env):  # noqa: F811
    run = canned_chat(env, "static")
    assert run.statuses == EXPECTED_STATUSES
    assert run.calls_per_turn == [5, 5, 6, 3, 4, 4]


def test_baseline_counts_near_the_measured_chat(env):  # noqa: F811
    """Layer 0: static caching, input + output counted. Measured live: about 230k (take four)."""
    run = canned_chat(env, "static")
    assert 170_000 <= run.total <= 270_000, run.total
    assert run.total == RECORDED["baseline"]


def test_the_simulator_reads_what_an_earlier_request_of_the_turn_wrote_and_clears_at_a_turn_start(env):  # noqa: F811
    run = canned_chat(env, "static")
    first, second = [r for r, t in zip(run.requests, run.turn_of) if t == 1][:2]
    assert CacheSim.read_of(first) == -1 and CacheSim.read_of(second) == CacheSim.written_end_of(first)
    assert CacheSim.read_of(run.requests[run.turn_of.index(2)]) == -1
