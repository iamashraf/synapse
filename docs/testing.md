# Testing

The Python suite has about 18,600 tests in 500 files. `scripts/run_tests.py` runs them in parallel shards, one per CPU core, in three tiers. Pick the smallest tier that covers your change.

## Tiers

| Tier | Command | What runs | When |
|------|---------|-----------|------|
| changed | `scripts/run_tests.py changed` | Test files that import or name what your branch changed | While you work |
| fast | `scripts/run_tests.py fast` | Every default test except `@pytest.mark.slow` | Before you hand work over |
| full | `scripts/run_tests.py full` | Every default test, `slow` included | Once, before a merge |

Pass extra pytest arguments after `--`:

```sh
scripts/run_tests.py fast -- -x -k voice
```

A single file still runs with plain pytest: `.venv/bin/python -m pytest tests/test_confirm.py`.

In a git worktree, link the main checkout's `.venv` and `models` into the worktree root first. Some tests expect `.venv/bin/python` there, and the `needs_models` tests read `models/`.

## How a run works

1. Test files are packed into shards, longest first, using the per-file times in `tests/durations.json`. The split is the same on every run.
2. Each shard is its own pytest process. A shard that runs past `--timeout` (default 900 s) is stopped, and the run fails.
3. Every failed test then runs again alone, one at a time. A test that passes alone is reported as a load flake. A test that fails again is a real failure.
4. A real failure listed in `tests/known_failures.txt` is reported apart and does not fail the run.

The summary prints at the end and is kept with every shard's output in `results/test-runs/<tier>-<time>/`. When the split has drifted, run `scripts/run_tests.py full --save-durations` and commit the new `tests/durations.json`. Other runs never touch it, so the split and the test order inside each shard stay fixed.

## How the changed tier picks tests

It lists the paths changed since the merge base with `main` (`--base` picks another ref), plus untracked files. Then:

- A Python module maps to every test file that imports it, directly or through other modules.
- A data file (under `flows/`, `prompts/`, a fixture) maps to the modules and tests that name it or its folder.
- Prose (`docs/`, top-level `.md`) maps to nothing.
- `tests/conftest.py`, `pytest.ini`, `pyproject.toml`, `uv.lock`, or a path nothing names, runs the fast tier instead.

## Markers

| Marker | Plain `pytest` | fast | full | Run it alone |
|--------|----------------|------|------|--------------|
| `slow` | runs | left out | runs | `pytest -m slow` |
| `needs_models` | runs | runs | runs | `pytest -m needs_models` |
| `real_scrypt` | runs | runs | runs | `pytest -m real_scrypt` |
| `timing` | left out | left out | left out | `pytest -m timing` |
| `network` | left out | left out | left out | `pytest -m network` |
| `claude` | left out | left out | left out | `pytest -m claude` (costs tokens) |

A command-line `-m` replaces the one in `pytest.ini`. Keep `not claude and not network and not timing` in any expression you write, or those tests run too:

```sh
.venv/bin/python -m pytest -m "not claude and not network and not timing and not needs_models"
```

`needs_models` tests load files from `models/` and fail without them. Fetch them with `scripts/fetch_models.py`, or leave the tests out as above in a checkout that has none.

## Slow tests

Each takes seconds even on an idle machine, so only the full tier runs them. List them with `.venv/bin/python -m pytest --collect-only -q -m slow`.

| Where | Why it is slow |
|-------|----------------|
| `test_audit_chain_concurrency.py` (all) | Worker subprocesses racing on one audit chain |
| `test_filler_timing.py` (all) | Fillers and slow bank calls on the real clock |
| `test_knowledge_filler.py`, slow searches (2) | Slow knowledge searches on the real clock |
| `test_knowledge_agents.py`, a yes spoken over the offer | 1.5 s of fake speech a sentence on the real clock |
| `test_session_options.py`, filler variants (2) | Slow bank calls on the real clock |
| `test_session_options.py`, prewarm imports | Imports the plugins in a fresh interpreter |
| `test_agent_secrets.py`, import reads no secret | Imports the worker in a fresh interpreter |
| `test_eval_client.py`, claude marker deselected | Runs pytest in a subprocess |
| `test_demo_scripts.py`, stale image refused | Runs `scripts/stack.sh`, which hashes the source tree |
| `test_callstate_transcript_stream.py`, unauthenticated flood | 2,500 requests |
| `test_callstate_messages.py`, `test_callstate_flow_routes.py`, one flood each | Many requests |
| `test_console_planted_hard_forms.py::test_probe_sse` | An app and event stream per planted form |
| `test_flow_engine_parity.py::test_the_scenarios_are_not_empty` | Runs every parity scenario |
| `test_tls_clients.py` (2), `test_tls_agent_identities.py` (1) | Start live mTLS servers |
| `test_run_tests.py`, changed-files map | Parses every module in the tree |
| `test_setup_e2e.py`, init to doctor | The setup CLI end to end with real certificates |
| `test_answer_set.py`, `test_knowledge_eval.py`, `test_knowledge_app.py`, one each | Embed the answer set or corpus with the real model |

## Simulated time

Spoken-session tests run on simulated time (`tests/virtual_clock.py`). The event loop clock and `time.time`, `time.perf_counter` and `time.monotonic` read one clock. It moves one microsecond per read while code runs, so no measured duration is zero. When the loop would otherwise wait, it jumps straight to the next timer. Every delay keeps its length and order, but a 30 s call takes about a second and machine load cannot reorder events.

Use `virtual_clock.run(coro)` in place of `asyncio.run` for any test that calls `run_voice_session`. The harness refuses to run without it.

## Cheap password hashing

Staff passwords, PINs and dates of birth hash with scrypt. At the production cost one hash takes about 40 ms. The autouse fixture `cheap_scrypt` in `tests/conftest.py` lowers the cost for tests. The tests that check the production cost carry `@pytest.mark.real_scrypt` and keep it.

## Web tests

The console has its own vitest suite (about 2,000 tests, 2 to 3 minutes):

```sh
cd synapse/console/web && npm test
```

## Race hunting

`tests/test_race_*.py` force interleavings on shared state: N threads or processes wait on a barrier (`tests/race_util.py`, `tests/race_procs.py`), start together, and repeat for many rounds. They assert invariants: the audit chain verifies, no update is lost, no id repeats, no read is torn, a lock is released. `test_race_audit_chain.py` also has a Hypothesis state machine for operation sequences (Hypothesis is in the dev group). No test sleeps to wait for a result.

| File | Shared state |
|---|---|
| `test_race_audit_chain.py` | HMAC chain: writer threads, rotation, competing openers, key rotation |
| `test_race_flock_stores.py` | Flows lock, demo seed file, sealed voiceprint store (threads and processes) |
| `test_race_hub_limits.py` | Event hub fan-out order, rate and call limiters, login lockout, staff ids, console audit file |
| `test_race_escalation.py` | Parking a call, one offer per agent, one accept wins |

Run the loop before merging a change to any of that code:

```sh
scripts/race_check.sh        # 20 runs
scripts/race_check.sh 100
```

It reruns the race tests and the older concurrency tests (audit chain, seed file, staff escalation, console SSE, TLS proxy, locks, call-state store) under one CPU burner per core (`RACE_BURNERS` to change). It stops at the first failure and prints the pytest command to reproduce it. With `pytest-randomly` installed it shuffles each run and prints the seed; without it, it passes `-p no:randomly`.
