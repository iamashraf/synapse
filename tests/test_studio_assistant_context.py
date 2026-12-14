"""What a builder chat counts against the session cap: a cache simulator behind the real request proxy, and a canned six-turn chat."""
from pathlib import Path

import pytest
from dataclasses import replace

from assistant_chat_sim import EXPECTED_STATUSES, CacheSim, canned_chat
from synapse.evals.client import MAX_TOKENS
from synapse.providers.config import load_config
from synapse.providers.registry import Providers
from synapse.studio.assistant.limits import AssistantLimits
from test_studio_assistant_worker import env  # noqa: F401 (fixture)

RECORDED = {"baseline": 186_731, "static_weighted": 207_172, "layers_1_2": 137_979, "propose_trim": 134_942}
# baseline: the canned chat under static caching, counted by the OLD rule (input + output), the calibration for scaled(): the live chat measured about 230k.
# static_weighted, layers_1_2, propose_trim: absolute totals under the weighted rule: static caching, history caching, history plus the propose trim.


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
    """Layer 0: static caching. The cap now counts cache reads at 0.1 and writes at 1.25, so the total is above the old input + output
    count (RECORDED["baseline"], 186,731, the calibration for scaled()). Measured live under the old rule: about 230k (take four)."""
    run = canned_chat(env, "static")
    assert run.total == RECORDED["static_weighted"] > RECORDED["baseline"]


def test_the_simulator_reads_what_an_earlier_request_of_the_turn_wrote_and_clears_at_a_turn_start(env):  # noqa: F811
    run = canned_chat(env, "static")
    first, second = [r for r, t in zip(run.requests, run.turn_of) if t == 1][:2]
    assert CacheSim.read_of(first) == -1 and CacheSim.read_of(second) == CacheSim.written_end_of(first)
    assert CacheSim.read_of(run.requests[run.turn_of.index(2)]) == -1



def test_builder_history_caching_counts_under_150k(env):  # noqa: F811
    run = canned_chat(env, "history")
    assert all(len(CacheSim.marks_of(r)) == 3 for r in run.requests)
    assert run.total <= 150_000, run.total  # modelled ~140k, absolute
    assert scaled(run.total) <= 175_000, scaled(run.total)  # scaled() calibrates on the old rule; recorded 169,951


def test_builder_history_caching_counts_the_recorded_absolute_total(env):  # noqa: F811
    """Not scaled: a uniform simulator error moves this total, where scaled() would hide it."""
    run = canned_chat(env, "history")
    assert run.total == pytest.approx(RECORDED["propose_trim"], rel=0.02), run.total
    assert run.total < RECORDED["static_weighted"] * 0.7  # history reads the call so far from the cache


def test_the_default_60k_cap_stops_the_chat_under_the_weighted_rule(env):  # noqa: F811
    """The cap still bites: the six-turn chat counts over 60k, so the default limit ends it early with a code-owned message."""
    run = canned_chat(env, "history", AssistantLimits())
    assert len(run.per_turn) < 6 and env.says()[-1]["code"] in ("limit", "unavailable")  # unavailable: under 1,024 tokens left, the call is refused
    assert 60_000 - MAX_TOKENS <= sum(run.per_turn) < 60_000 + 15_000  # stopped at the last call that fit, at most one call past


def test_the_default_60k_cap_stops_the_static_chat_too(env):  # noqa: F811
    run = canned_chat(env, "static", AssistantLimits())
    assert len(run.per_turn) < 6 and env.says()[-1]["code"] in ("limit", "unavailable")


BUILDER_CACHING = {"providers.toml": "history", "providers.local.toml": "static"}  # Task 6 changes the first to "tail"


@pytest.mark.parametrize("name", BUILDER_CACHING)
def test_each_shipped_providers_file_sets_a_builder_caching_its_entries_accept(name):
    reg = Providers(load_config(Path("deploy") / name, env={}), env={})
    r = reg.resolve("builder")
    assert r.caching == BUILDER_CACHING[name] and reg.resolved_problem("builder", r) is None


def test_propose_trim_lowers_the_chat_total(env):  # noqa: F811
    """The trim saves the values of every proposal call: at least 2,000 counted tokens against the total recorded before it."""
    assert canned_chat(env, "history").total <= RECORDED["layers_1_2"] - 2_000
