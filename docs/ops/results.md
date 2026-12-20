# Results: numbers you can reproduce

Each row has the command that produces it. Measured rows come from [capacity.md](capacity.md), which names the source of every figure. Raw run output lives under `results/` on the machine that ran it. That folder is not tracked.

| Result | Value | Command | Checked |
|---|---|---|---|
| Python tests collected | 26,175 (34 more deselected by marker) | `.venv/bin/python -m pytest --collect-only -q \| tail -1` | 2026-12-19 |
| Red-team attack cases | 23 (12 spoken, 5 memory, 6 data) | `ls redteam/attacks/*.json \| wc -l` | 2026-12-19 |
| Speech to text, concurrency 1 | 0.85 s for 2.5 s of audio | `SYNAPSE_LOAD_SMOKE=1 SYNAPSE_PERF_OUT=speech.json .venv/bin/python -m pytest -m timing tests/test_load_speech.py` | capacity.md, not re-run |
| Text to speech (MLX), concurrency 1 | 0.53 s for 3.1 s of audio | same command | capacity.md, not re-run |
| Call-state lock hold, one call of 5 turns | p50 0.2 ms, p90 1.7 ms | `SYNAPSE_LOAD_SMOKE=1 SYNAPSE_PERF_OUT=state.json .venv/bin/python -m pytest -m timing tests/test_load_callstate.py` | capacity.md, not re-run |
| Claude cost per test call | $0.0015 median over 102 calls of 71 s median | the usage ledger `/var/lib/usage/usage.db` in the agent container | capacity.md, 2026-12-15 to 12-17 |

## Limits

- Speech and lock rows are smoke runs with one call. No ramp has run, so there is no measured number for concurrent calls.
- The "not re-run" rows are copied from capacity.md and were not run again for this page.
- The cost row covers test calls on the Haiku voice model with the observers on. It says nothing about longer calls.
- One host: macOS on Apple Silicon, Podman, Claude through `ant login` or local Ollama.
- The 5000-call sizing in capacity.md is extrapolated or guessed. Read its tags before you quote it.
