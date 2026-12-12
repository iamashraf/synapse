# Testing

The Python suite has 23,658 default tests in 636 files (22 more are left out by marker, see Markers). `scripts/run_tests.py` runs them in parallel shards, one per CPU core, in three tiers. Pick the smallest tier that covers your change.

## Zero flakes

A test that passes only sometimes is a failing test. There are no retries, no `flaky` markers and no known-failure list. Fix the cause (the one exception is the load tier below): inject a clock, wait on a condition instead of a fixed sleep, use unique ports and temp paths. A skip needs a reason that still applies, such as a missing platform tool or an opt-in service (see Skips). Run a suspect test under load to see it fail:

```sh
for i in 1 2 3 4 5 6 7 8; do perl -e 'alarm 300; 1 while 1' & done   # busy loops
.venv/bin/python -m pytest tests/test_x.py                           # repeat; a CPU-starved run exposes races
pkill -f 'alarm 300'
```

## Tiers

| Tier | Command | What runs | When |
|------|---------|-----------|------|
| changed | `scripts/run_tests.py changed` | Test files that import or name what your branch changed | While you work |
| fast | `scripts/run_tests.py fast` | Every default test except `@pytest.mark.slow` | Before you hand work over |
| full | `scripts/run_tests.py full` | Every default test, `slow` included | Once, before a merge |
| load | `scripts/run_tests.py load` | Only the `load_sensitive` tests, in one process | Before a merge, with nothing else running |
| smoke | `scripts/test_fast.sh` | Config, guard, policy, studio, prompt, registry, schema, flow document and console route tests, one process (about 8,200 tests, under 3 minutes) | Before a merge, to catch a stale `openapi.json` or contract break early. Not a replacement for `full` |

Pass extra pytest arguments after `--`:

```sh
scripts/run_tests.py fast -- -x -k voice
```

A single file still runs with plain pytest: `.venv/bin/python -m pytest tests/test_confirm.py`.

In a git worktree, link the main checkout's `.venv` and `models` into the worktree root first. Some tests expect `.venv/bin/python` there, and the `needs_models` tests read `models/`.

## How a run works

1. Test files are packed into shards, longest first, using the per-file times in `tests/durations.json`. The split is the same on every run.
2. Each shard is its own pytest process. A shard that runs past `--timeout` (default 900 s) is stopped, and the run fails.
3. Every failed test then runs again alone, one at a time. The rerun only labels the failure: "flaky" if it passes alone, "failed" if it fails again. Both fail the run.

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
| `load_sensitive` | runs | left out | left out | `scripts/run_tests.py load` |
| `timing` | left out | left out | left out | `pytest -m timing` |
| `network` | left out | left out | left out | `pytest -m network` |
| `claude` | left out | left out | left out | `pytest -m claude` (costs tokens) |

A command-line `-m` replaces the one in `pytest.ini`. Keep `not claude and not network and not timing` in any expression you write, or those tests run too:

```sh
.venv/bin/python -m pytest -m "not claude and not network and not timing and not needs_models"
```

`needs_models` tests load files from `models/` and fail without them. Fetch them with `scripts/fetch_models.py`, or leave the tests out as above in a checkout that has none.

## Load tier

A test is `load_sensitive` only when its nature is a wall-clock or throughput bound: it boots a process and waits for it against a deadline, or reads a stream for a fixed wall-clock window. A race in a test is a bug: fix it with a condition or an injected clock (see `Harness.settle` in `tests/session_harness.py`), never with this marker, a longer timeout or a skip.

`fast`, `changed` and `full` leave these tests out, so a loaded run never fails on them. `load` runs only them, in one pytest process, and fails like any tier. Run it when nothing else is running on the machine:

```sh
scripts/test_slot.sh .venv/bin/python scripts/run_tests.py load
```

`tests/test_run_tests.py` checks that every marked test is collected by `load` and by no other tier.

## Skips and deselected tests

A default run skips about 114 tests. Each has an external reason:

| Reason | Count (approx.) | How to run them |
|--------|-----------------|-----------------|
| Postgres only (graph engine, saver, constraints, locks, copy, primitives) | about 70 | See "Running on Postgres" below |
| `models/` missing | 3 | `scripts/fetch_models.py` |
| `gepa` not installed | 1 | `uv sync --locked --group optimiser` |
| Speech venv or weights, owner call file, console build, WER hyp files | 1 each | Local files named in the skip reason |
| `sqlite_only` | a few | Run on the SQLite backend (the default) |

The 22 deselected tests carry `claude` (21, live Claude calls, cost tokens) or `timing` (1, a wall-clock bound). `pytest.ini` leaves them out and no tier runs them. Run them by hand with `-m claude` or `-m timing`.

No CI runs the `claude` tests. Run `-m claude` after you change observer, guard or prompt code.

### Running on Postgres

Start your own throwaway server from the stack's pinned image (the digest in `deploy/compose.yaml`, Postgres 18.7), with the committed settings, pg_hba and bootstrap. Never use a stack container. The folder you mount must sit under your home: the Podman VM does not see `/tmp`.

```sh
mkdir -p results/pgtest && printf 'pgtestpw' > results/pgtest/pw
printf 'local all postgres peer\nhost all all all scram-sha-256\n' > results/pgtest/hba.conf
podman run -d --rm --name synapse-pgtest-$USER -p 127.0.0.1:55432:5432 --user 70:70 \
  -e PGDATA=/var/lib/postgresql/data -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=adminpw -e POSTGRES_DB=postgres \
  -v $PWD/deploy/callstate-postgres.conf:/etc/synapse/postgresql.conf:ro -v $PWD/results/pgtest/hba.conf:/etc/synapse/pg_hba.conf:ro \
  -v $PWD/results/pgtest/pw:/run/secrets/callstate_pg_password:ro \
  -v $PWD/deploy/callstate-pg-bootstrap.sh:/var/lib/postgres/initdb/10-callstate-bootstrap.sh:ro \
  cgr.dev/chainguard/postgres@sha256:69ae93d5150b50f20b5fa5d13914e33f04aa54a30edecf936788af663ee4f867 \
  -c config_file=/etc/synapse/postgresql.conf -c fsync=off -c full_page_writes=off
```

`fsync=off` is for the test server only. Each test creates and drops a schema, and with `fsync` on a loaded machine the checkpoints run for minutes. A statement then passes the 15 s client deadline, the store reconnects and tests fail with 503. The whole suite passes on it (about 23,600 tests with `STORE_BACKENDS=postgres`).

Set the keys and the backend, then run:

```sh
export CALLSTATE_PG_HOST=127.0.0.1 CALLSTATE_PG_PORT=55432 CALLSTATE_PG_DBNAME=callstate CALLSTATE_PG_USER=callstate \
  CALLSTATE_PG_PASSWORD_FILE=$PWD/results/pgtest/pw STORE_BACKENDS=postgres
.venv/bin/python -m pytest tests/test_callstate_pg*.py tests/test_callstate_graph_*.py   # the Postgres-only files
CALLSTATE_PG_TEST_CONTAINER=synapse-pgtest-$USER .venv/bin/python -m pytest tests/test_callstate_pg_faults.py   # pause and restart tests
scripts/run_tests.py full --jobs 6 --no-rerun   # the whole suite on Postgres
```

- `STORE_BACKENDS=sqlite,postgres` runs every test on both stores.
- Keep `--jobs` at 6 or fewer: the role allows 30 connections and each running test holds about 4.
- The fault tests pause and restart the container, so run that file alone, never inside a parallel run.
- `test_callstate_pg_live.py` starts its own container and is a separate opt-in: `CALLSTATE_PG_IT_PYTHON=.venv/bin/python`.
- To check for deadlocks and lock waits, add `-c log_lock_waits=on -c deadlock_timeout=1s -c log_min_duration_statement=2000 -c log_destination=stderr` to the `podman run`. After the run, `scripts/pg_lock_report.py synapse-pgtest-$USER` reads `podman logs` and exits 1 on any `deadlock detected` or lock wait over `--max-wait-ms` (default 2000). It lists statements over 2 s but does not fail on them. `--log-file` reads a saved log.
- The lock tests hold locks on purpose (`test_callstate_pg_locks.py`, `test_callstate_pg_primitives.py`, `test_callstate_pg_faults.py` and the frozen-statement test in `test_callstate_graph_saver.py`). A full run therefore reports 9 waits of 1 to 4 s: expect them, or gate on a run that leaves those files out (`-- --ignore=tests/test_callstate_pg_locks.py` and so on). Any other wait, and every deadlock, is a defect.
- Remove the server when done: `podman rm -f synapse-pgtest-$USER`.

Strict `xfail` marks (8) record gaps in the code, not flaky tests: each fails the run if it starts to pass, so remove the mark when the gap is closed.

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
| `test_tls_clients.py` (2) | Start live mTLS servers |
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

## Benchmarks and probes (run by hand)

These scripts are not in any tier. Each needs a running stack or local models.

| Script | What it checks |
|---|---|
| `scripts/bench_stt_realtime.py CLIP.wav` | Early partials from the realtime STT route (run with `.venv-stt/bin/python`) |
| `scripts/bench_tts_stream.py` | Kokoro time to first audio, whole utterance against stream |
| `scripts/eval_general_help.py` | General-help retrieval against the gate floor, offline |
| `scripts/parity_live.sh --engine direct\|langgraph` | Five scripted calls per engine (see `e2e/README.md`) |
| `scripts/room_text_probe.py CALL_ID` | Text streams a live call room carries. Uses `wss://call.localhost:9980` when `STACK_MTLS=1`, else `ws://127.0.0.1:9980` |

The speech-model comparison has its own section in [local-models.md](local-models.md#stt-benchmark).
