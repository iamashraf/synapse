# Testing

The Python suite has 26,504 default tests in 794 files (36 more are left out by marker). `scripts/run_tests.py` runs them in parallel shards, one per CPU core. Pick the smallest tier that covers your change.

## Zero flakes

A test that passes only sometimes is a failing test. There are no retries, no `flaky` markers and no known-failure list. Fix the cause: inject a clock, wait on a condition instead of a fixed sleep, use unique ports and temp paths. A skip needs a reason that still applies (see Skips). To make a suspect test fail, run it under CPU load:

```sh
for i in 1 2 3 4 5 6 7 8; do perl -e 'alarm 300; 1 while 1' & done   # busy loops
.venv/bin/python -m pytest tests/test_x.py                           # repeat
pkill -f 'alarm 300'
```

## Tiers

| Tier | Command | What runs | When |
|------|---------|-----------|------|
| changed | `scripts/run_tests.py changed` | Test files that import or name what your branch changed | While you work |
| fast | `scripts/run_tests.py fast` | Every default test except `slow` | Before you hand work over |
| full | `scripts/run_tests.py full` | Every default test, `slow` included | Once, before a merge |
| pg | `scripts/run_tests.py pg` | Only the files that skip without Postgres, on a throwaway server | After a store or graph change |
| load | `scripts/run_tests.py load` | Only `load_sensitive` tests, in one process | Before a merge, with nothing else running |
| smoke | `scripts/test_fast.sh` | Config, guard, policy, studio, prompt, registry, schema, flow document and console route tests, one process (about 8,800 tests, about 5 minutes or less) | Before a merge, to catch a stale `openapi.json` or contract break early. Not a replacement for `full` |

Extra pytest arguments go after `--`: `scripts/run_tests.py fast -- -x -k voice`. A single file runs with plain pytest: `.venv/bin/python -m pytest tests/test_confirm.py`.

In a git worktree, link the main checkout's `.venv` and `models` into the worktree root first.

## How a run works

1. Files are packed into shards, longest first, using `tests/durations.json`. The split is the same on every run.
2. Each shard is its own pytest process. A shard past `--timeout` (default 900 s) is stopped and the run fails.
3. Each failed test reruns alone. It is labelled "flaky" if it passes, "failed" if it fails again. Both fail the run.

The summary and every shard's output are kept in `results/test-runs/<tier>-<time>/`.

The summary lists passed, skipped and xfailed counts apart, and skips grouped by reason. Each run also writes `outcomes.json`: the outcome and skip reason of every test id.

To check that a change keeps the suite whole, run `scripts/run_tests.py full --compare results/test-runs/<before-run>`. It compares test by test and fails on:

- a test that passed and now fails, skips or is killed;
- an xfail that became a skip, or a skip whose reason changed;
- any other change of outcome, except to a pass;
- a test that is gone, unless `--allow-removed <id>` names it (an exact id or a glob). A test split by `clock_bound` is not gone: `name` is compared with `name[functional]`, and `name[p]` with `name[functional-p]`.

A new test is listed and does not fail the run, nor does a test that now passes. The baseline is read before the run starts, so a wrong path fails at once. A run of main's runner wrote no `outcomes.json`: its `shard*.jsonl` logs are read instead. Those log an xfail as a skip and hold no skip reason, so against them a skip may turn into an xfail and reasons are not compared.

The first compare against main needs one allowance. Tests moved whole to `load_sensitive` are deselected in `fast` and `full` on purpose, so they read as removed. Allow exactly the moved ids, the ones with no `[bounded]` in the id:

```
.venv/bin/python -m pytest --collect-only -q -m load_sensitive | grep :: | grep -v '\[bounded\]' > moved.txt
args=(); while read -r id; do args+=(--allow-removed "$id"); done < moved.txt
scripts/run_tests.py full --compare results/test-runs/<main-run> "${args[@]}"
```

Each id is matched exactly, brackets included. Any other removed id still fails the run.

When the split has drifted, run `scripts/run_tests.py full --save-durations` and commit `tests/durations.json`. No other run touches it.

## How the changed tier picks tests

It lists paths changed since the merge base with `main` (`--base` picks another ref), plus untracked files.

- A Python module maps to every test file that imports it, directly or through other modules.
- A data file (under `flows/`, `prompts/`, a fixture) maps to the modules and tests that name it or its folder.
- Prose (`docs/`, top-level `.md`) maps to nothing.
- `tests/conftest.py`, `pytest.ini`, `pyproject.toml`, `uv.lock`, or a path nothing names, runs the fast tier.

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

A command-line `-m` replaces the one in `pytest.ini`. Keep `not claude and not network and not timing` in any expression you write:

```sh
.venv/bin/python -m pytest -m "not claude and not network and not timing and not needs_models"
```

`needs_models` tests read `models/` and fail without it. Fetch it with `scripts/fetch_models.py`.

## Load tier

Mark a test `load_sensitive` only when it is a wall-clock or throughput bound: it boots a process and waits against a deadline, or reads a stream for a fixed window. A race is a bug: fix it with a condition or an injected clock (see `Harness.settle` in `tests/session_harness.py`), never with this marker, a longer timeout or a skip.

`fast`, `changed` and `full` leave these tests out. A test that asserts a time bound takes the `clock_bound` fixture (`tests/conftest.py`) and writes the bound as `assert not clock_bound or took < 2`. It then runs twice: the `functional` run asserts everything but the clock in every tier, and the `bounded` run is `load_sensitive`. `tests/test_wall_clock_asserts_are_marked.py` fails on an unguarded bound. A test with no assert but the clock, or one that races a deadline, carries the mark itself. Run `load` with nothing else running:

```sh
scripts/test_slot.sh .venv/bin/python scripts/run_tests.py load
```

`tests/test_run_tests.py` checks that `load` and no other tier collects each marked test. The `ci` workflow is disabled, so run tiers by hand. The `load` workflow runs `load` every Monday and on demand (`.github/workflows/load.yml`, on an otherwise idle runner), so these tests run somewhere without a person remembering. Run it by hand before a release as well.

The load tier has no Postgres server, so the bounded runs in the files that need one (`test_callstate_graph_saver.py`, `test_callstate_pg_primitives.py`) belong to `ci.yml`'s `postgres` job, in a step of their own after the parallel run. `tests/test_run_tests.py` fails if a bounded Postgres test is in no such step. `test_callstate_pg_faults.py` pauses and restarts its server, so it runs in no CI job, bounded or functional: run it by hand (see "Running on Postgres").

## Skips and deselected tests

A default run skips about 113 tests, each for an external reason:

| Reason | Count (approx.) | How to run them |
|--------|-----------------|-----------------|
| Postgres only (graph engine, saver, constraints, locks, copy, primitives) | about 70 | See "Running on Postgres" |
| `models/` missing (memory calibration only) | 3 | `scripts/fetch_models.py` |
| `gepa` not installed | 1 | `uv sync --locked --group optimiser` |
| Speech venv or weights, owner call file, console build, WER hyp files | 1 each | Local files named in the skip reason |
| `sqlite_only` | a few | Run on SQLite (the default) |

Other tests, marked `needs_models`, do not skip without `models/`: they fail (26 when this was measured), so a missing model is never a silent pass. `fast` and `full` check once at the start that every file `scripts/fetch_models.py` downloads is in `models/`. When one is missing they print `models missing: run scripts/fetch_models.py` and list the failures that need it as one group apart from the real failures. They exit nonzero when that group is not empty, so a run that selects no `needs_models` test passes without `models/`; a bare `fast` selects 23 of them and fails. Only a `FileNotFoundError` that names a `models/` file joins the group: any other failure of a `needs_models` test is listed as a real failure. So `full` cannot pass on a checkout without models (it selects all 26) and a new failure is not hidden among the 26. Run `scripts/fetch_models.py` once to download the files.

The 22 deselected tests carry `claude` (21, live Claude calls) or `timing` (1). No tier and no CI runs them. Run `-m claude` after you change observer, guard or prompt code.

### Running on Postgres

Start your own throwaway server from the stack's pinned image (the digest in `deploy/compose.yaml`, Postgres 18.7). Never use a stack container. The mounted folder must sit under your home: the Podman VM does not see `/tmp`.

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

`fsync=off` is for this test server only. With `fsync` on a loaded machine, checkpoints run for minutes, a statement passes the 15 s client deadline and tests fail with 503. The whole suite passes on it (about 23,600 tests with `STORE_BACKENDS=postgres`).

```sh
export CALLSTATE_PG_HOST=127.0.0.1 CALLSTATE_PG_PORT=55432 CALLSTATE_PG_DBNAME=callstate CALLSTATE_PG_USER=callstate \
  CALLSTATE_PG_PASSWORD_FILE=$PWD/results/pgtest/pw STORE_BACKENDS=postgres
.venv/bin/python -m pytest tests/test_callstate_pg*.py tests/test_callstate_graph_*.py   # the Postgres-only files
CALLSTATE_PG_TEST_CONTAINER=synapse-pgtest-$USER .venv/bin/python -m pytest tests/test_callstate_pg_faults.py   # pause and restart tests
scripts/run_tests.py pg                         # only the files that skip without Postgres
scripts/run_tests.py full --jobs 6 --no-rerun   # the whole suite on Postgres
```

- `STORE_BACKENDS=sqlite,postgres` runs every test on both stores.
- Keep `--jobs` at 6 or fewer: the role allows 30 connections and each running test holds about 4.
- The fault tests pause and restart the container. Run that file alone, never in a parallel run.
- `test_callstate_pg_live.py` starts its own container and is a separate opt-in: `CALLSTATE_PG_IT_PYTHON=.venv/bin/python`.
- Deadlock and lock-wait check: add `-c log_lock_waits=on -c deadlock_timeout=1s -c log_min_duration_statement=2000 -c log_destination=stderr` to the `podman run`. After the run, `scripts/pg_lock_report.py synapse-pgtest-$USER` reads `podman logs` and exits 1 on any `deadlock detected` or lock wait over `--max-wait-ms` (default 2000). It lists statements over 2 s without failing. `--log-file` reads a saved log.
- The lock tests hold locks on purpose (`test_callstate_pg_locks.py`, `test_callstate_pg_primitives.py`, `test_callstate_pg_faults.py`, and the frozen-statement test in `test_callstate_graph_saver.py`). A full run reports 9 waits of 1 to 4 s: expect them, or leave those files out with `-- --ignore=...`. Any other wait, and every deadlock, is a defect.
- Remove the server when done: `podman rm -f synapse-pgtest-$USER`.

8 strict `xfail` marks record gaps in the code. Each fails the run if it starts to pass: remove the mark when the gap closes.

## Scan tests

A test that reads source files names its folder through a constant in `tests/scan_roots.py` and reads the files with `scan(root, pattern, floor)`. A missing folder or fewer files than the floor fails the test. After a folder move, change the path in `scan_roots.py` only.

`tests/test_scan_canary.py` (slow) runs every test that lists a repo folder with those listings emptied. A test that still passes checks nothing, and fails the canary. `pytest.ini` sets `empty_parameter_set_mark = fail_at_collect`, so a parametrize over files that finds none fails collection instead of skipping. The canary runs with `-o empty_parameter_set_mark=skip`, so such a file still collects and its other tests run; any collect error fails the canary.

## Slow tests

Each takes seconds on an idle machine, so only `full` runs them. List them: `.venv/bin/python -m pytest --collect-only -q -m slow`. They fall in four groups:

- Real-clock timing: fillers, slow bank calls and slow knowledge searches (`test_filler_timing.py`, `test_knowledge_filler.py`, `test_knowledge_agents.py`, `test_session_options.py`).
- Subprocess and fresh-interpreter runs: audit chain workers, plugin and worker imports, `test_eval_client.py`, `test_demo_scripts.py` (runs `stack.sh`), `test_tls_clients.py`, `test_setup_e2e.py` (real certificates).
- Floods: `test_callstate_transcript_stream.py` (2,500 requests), `test_callstate_messages.py`, `test_callstate_flow_routes.py`.
- Whole-suite scans: `test_flow_engine_parity.py`, `test_run_tests.py` (parses every module), `test_console_planted_hard_forms.py::test_probe_sse`.

## Simulated time

Spoken-session tests run on simulated time (`tests/virtual_clock.py`). The event loop clock, `time.time`, `time.perf_counter` and `time.monotonic` read one clock. It moves one microsecond per read while code runs, and jumps to the next timer when the loop would wait. A 30 s call takes about a second and load cannot reorder events.

Use `virtual_clock.run(coro)` in place of `asyncio.run` for any test that calls `run_voice_session`. The harness refuses to run without it.

## Cheap password hashing

Staff passwords, PINs and dates of birth hash with scrypt (about 40 ms at production cost). The autouse fixture `cheap_scrypt` in `tests/conftest.py` lowers the cost. Tests that check the production cost carry `@pytest.mark.real_scrypt`.

## Web tests

The console has a vitest suite (about 2,000 tests, 2 to 3 minutes):

```sh
cd synapse/console/web && npm test
```

## Race hunting

`tests/test_race_*.py` force interleavings on shared state: threads or processes wait on a barrier (`tests/race_util.py`, `tests/race_procs.py`), start together and repeat for many rounds. They assert invariants: the audit chain verifies, no update is lost, no id repeats, no read is torn, a lock is released. `test_race_audit_chain.py` also has a Hypothesis state machine.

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

It reruns the race tests and the older concurrency tests (audit chain, seed file, staff escalation, console SSE, TLS proxy, locks, call-state store) under one CPU burner per core (`RACE_BURNERS` to change). It stops at the first failure and prints the pytest command to reproduce it. With `pytest-randomly` it shuffles each run and prints the seed.

## Knowledge answer gate

`scripts/eval_gate.py` grades spoken knowledge answers against fixed targets. It runs on the host and asks the real grounding provider, so it needs the host grounding file ([ground-provider](tech/ground-provider.md#run-it-from-the-host)). The held-out set is read once, from a clean commit, so the gate checks everything it can before it reads a question.

1. **Config.** The grounding file loads and the search budget passes the rule below. Else exit 2.
2. **Probe.** Every provider's capabilities load and allow use. Else exit 2. No search is sent.
3. **Search pass.** Every question's first search, before any model call. A failed search is retried once after 1 s (the worker on a call does not retry). A second failure is exit 2 with no question answered or judged. The provider has seen the questions, but no model has.
4. **Answers and judge.** A later outage (a tool round's search, after its retry) crashes the run: exit 3, no table and no results file. On `--set heldout` the model has by then seen some held-out questions, so whether to run it again is the owner's call.

The budget rule: the run starts when `KNOWLEDGE_TIMEOUT_S` is at least 6.5, or when every provider sets `timeout_s` and the budget honours each in full (no clamp). A provider's `timeout_s` is its owner's statement that it covers that provider's p95. The default 6.5 lets citetrail's `timeout_s = 5.0` run in full (measured p95 3.4 s, max 8.3 s).

Run the tuning set first (`--set tune`). Run `--set heldout` once, when that passes.

## Turn performance

`tests/test_turn_perf.py` measures our own code's time on a caller turn. The fake model, bank, knowledge service and voice each answer after a fixed delay. Wall time less those delays is our time: hooks, guard, output checks, tool plumbing and hand-off.

- Turn classes: no tool, tool, knowledge, hand-off. Each runs 12 times and the test asserts medians.
- Bound: our time per stage, and the loop's longest stall, stay under three quarters of the shortest fake delay (150 ms). One more serial call to a fake fails the test.
- A second test runs 50 turns on one call after `gc.freeze()` (as `prewarm` does). It checks that tasks stay flat, memory grows only with the history and GC pauses stay short.

```sh
SYNAPSE_PERF_OUT=perf.json .venv/bin/python -m pytest tests/test_turn_perf.py -m timing
```

`SYNAPSE_PERF_OUT` writes p50, p90 and max per class and stage as JSON. STT, model, voice and network time need a live call.

The load tests (`tests/test_load_calls.py`, `tests/test_load_callstate.py`, `tests/test_load_speech.py`) write the same JSON shape per step of a ramp. [ops/capacity.md](ops/capacity.md) says how to run them and what they feed.

## Voice load ramp

`scripts/perf/` places N real voice calls at the same time through LiveKit against the live stack. Run one step per N (10, 20, 50, 100) and compare the steps to see where latency or failures climb. It costs Claude spend, so it never runs in a test tier.

```sh
DEMO_LLM_OK=1 .venv/bin/python -m scripts.perf.run step --n 10 --live --ramp 30
.venv/bin/python -m scripts.perf.run compare n10 n20 n50
.venv/bin/python -m scripts.perf.run analyze n10   # re-read Langfuse for a saved step, no calls
```

Each call joins as a caller on +15550100001 and plays six cached `say` WAVs with 1 to 3 s of think time. The turns cover no tool, a verification tool, the hand-off to general help and knowledge questions. Every tenth call talks over the agent's first reply (barge-in). The class of each turn comes from its Langfuse spans, not from the script.

Output goes to `results/perf/<label>/`: `step.json` (p50, p90, p99 and max per class and stage, the shape `tests/test_turn_perf.py` writes), `report.md`, and `driver.json` with the raw calls.

| Measure | Meaning |
|---|---|
| connect, agent_join, greeting | gateway token to room joined, to the agent in the room, to the first agent audio |
| e2e_client | caller's last sample to the first loud agent audio; a filler counts, so a negative playout on a knowledge turn likely means one |
| eot, llm1, llm2, tool, tts_ttfb, handoff_span | from Langfuse, matched by call id |
| transfer_line_gap, new_agent_gap | hand-off turns: caller stop to the start of the new agent's fixed transfer line, and to the start of its answer (its first model reply) |
| barge_stop | caller starts talking over the agent to the agent's audio stopping |
| failures | no_token, refused_by_limit (gateway 403/429), join_failed, no_agent, no_greeting, turn_hang, dropped, aborted |

A thread samples every 2 s: host swap and load, the RSS of the host Whisper and speech servers, CPU and memory per container from `podman stats`, and job processes per agent replica (the idle prewarmed process counts as one). Container CPU comes from `cpu_time` deltas, 100 = one core. Calls run in `ceil(N/10)` processes (`--procs`). Each one reports its loop lag and CPU, so a loaded generator shows.

Comparing arms of one setting:

- `step --arm KEY=VAL` (repeatable) records the arm's stack env in `step.json`, next to every `SPEECH_*` of the run's own process. The stack's env is not read.
- The report splits every stage into held turns (eot at or above 0.9 x the ceiling, `SPEECH_ENDPOINT_MAX` default 2.5, or the turn's own `eot.ceiling_hit`) and fast turns, and prints the held share per class.
- `compare --base A [--base B] --arm C` gives arm minus pooled base p50 on fast turns with a bootstrap 95% band (2000 resamples, seed 0).
- Two bases add an A/A check. A result is "within A/A noise" when its band includes 0 or it is smaller than the A/A difference.
- `--assume KEY=VAL` fills env for old runs that recorded none.
- Read an arm on the stage it changes. Do not use class p50 `e2e_client` as the decision metric.
- A provider delay arm (the provider sleeps before it answers): set `PERF_PROVIDER_DELAY_S` in the run's env, or pass `--arm PERF_PROVIDER_DELAY_S=0.2`. The report prints it. Nothing in this repo applies the sleep: the provider must read the key. The provider reports no applied delay, and a retrieval time cannot show one, so the report prints "declared X s, not applied (provider does not report)" and never "verified". Speech of earlier lines (transfer line, fillers) is the `other_speech` stage.

The report ends with a per-turn waterfall (`scripts/perf/waterfall.py`):

- Each turn is split from the caller's last sample to the answer's first audio: input_lag, eot_wait, stt (past the wait), retrieval (the search's own `knowledge_search` span; one begun on the final transcript counts only past the wait), tool, hook (`hook_with_search` on a knowledge turn traced before that span, marked `no-search-span`: do not compare its retrieval or hook with newer runs), llm (request to first token), to_tts (first token to the first sentence's TTS request), tts_ttfb, tts_to_play, to_caller. Stages never overlap: an overlapped second counts once, in the earlier stage. `residual` is what no span holds, such as the gap between the hook and the model request.
- `answer_start` is the first audio after the filler. The worker's playout span says which is which: `synapse.turn.answer` is false for a waiting line (`lines.FILLERS`) and true for the answer. The caller records its loud runs (`segments`, 0.4 s apart); the answer onset is the run nearest the worker's answer start plus the turn's server-to-caller offset (`src` client), else that sum (`derived`). With no filler it equals `e2e_client`.
- Worker stages sit on the worker clock; `input_lag` and `to_caller` cross to the caller clock and are signed. A negative one marks the turn `skew` and the report warns (only their sum is skew-free). On a hand-off turn `answer_start` is the new agent's answer, after the transfer line.
- Per class: p50, p90, p95 and n. A p90 under 10 turns prints `n<10`, a p95 under 30 prints `n<30`. The header gives the arm env, commit, held share and provider delay arm.
- A step saved before this existed has no waterfall; the report says so. Run `analyze` on it again (Langfuse up) to add one, or skip it.

Guards:

- Budget: the step books its projected cost in the demo spend ledger before any call. It refuses when the ledger total plus the projection passes `--cap` (default and maximum $20). The projection is N times the measured p90 cost per call of the latest step, plus 25%.
- Abort: host swap over `--max-swap-gb` (default 6), more than 30% failed in the last 20 finished calls (after 10 have finished), or `results/perf/STOP` exists. An abort hangs up only the step's own calls. The step refuses to start when swap is already over the line.

The stack's admission limits apply to one caller address: the gateway admits 6 sessions a minute per IP (a constant in `synapse/customer/session.py`), and call-state allows 3 live calls per peer and 12 in all. Agent replicas refuse jobs at 70% of their memory limit. The step prints a warning when N and `--ramp` pass them. Raise these on the stack under test before N=10, or the step measures the limits (`refused_by_limit`, `no_agent`).
