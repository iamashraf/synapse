# scripts

An index of what is here, by group. Each file's header says how to run it. `COMPOSE_PROJECT` (default `synapse`) sets the container and volume names every stack script uses.

## Stack and setup

- `setup.sh`: one-time setup of a fresh clone: environments, models, forks, images.
- `synapse`: secrets and certificate CLI (`doctor`, `init`, `rotate`; see `docs/2-certs-and-secrets.md`).
- `stack.sh`: start, stop, reset and inspect the stack.
- `build_images.sh`, `app_src_id.sh`: build the images; the id of what the app image copies.
- `fetch_models.py`, `fetch_forks.sh`, `verify_manifest.py`: fetch and verify what `deploy/manifest.toml` pins.
- `pki.py`, `wt_cert.py`, `restart_langfuse.sh`: the certificate engine, the QUIC certificate and the renewal hook.
- `ollama_models.sh`, `ollama_smoke.sh`: local model management and a smoke test.
- `prove_mtls_compose.py`, `scan_images.sh`: a live mTLS proof and an image scan, run on demand.

## Operations

- `backup.sh`, `backup_store.py`: nightly backup and restore into staging (`docs/ops/backup-restore.md`).
- `callstate_pg.sh`, `pg_lock_report.py`: call-state Postgres tools.
- `audit_verify.py`: check an audit chain.
- `call_story.sh`, `check_trace_completeness.py`, `check_inspect_clean.sh`: look at one call; check traces and secrets on the live stack.
- `check_compose_secrets.py`: no credential inline in compose.
- `promptfoo_offline.sh`: the offline promptfoo red team (dev only): `check`, `canary`, `run`, `verify`. See `docs/ops/promptfoo-offline.md`.
- `preflight`, `scratch_reset`: check the machine before `up`; wipe all app state to a first run (both are subcommands of `scripts/synapse`).
- `enrol_caller`, `smoke_call`: enrol the test callers (wraps `scripts/seed`); one silent test call (wraps `e2e/smoke-call.mjs`).
- `studio_reset.sh`, `replay.py`: reset the studio; replay a recorded call against a candidate.
- `studio_preflight.py`: before a deploy, list the live agents and tools this code would refuse (`docs/tech/startup-seeding.md`).

## Tests and checks

- `run_tests.py`, `test_fast.sh`, `test_slot.sh`, `race_check.sh`: the test runner, the smoke tier, the slot limit, a race hunt.
- `perf/`: the voice load ramp, N real concurrent calls per step (`docs/4-testing.md`, Voice load ramp).
- `perf/eot_probe.py`: the worker's end-of-turn model on synthetic finished and paused lines, offline; endpointing options and hesitation WAVs for a live A/B.
- `preflight*.py`: the demo preflight (console, gateway and call-state on loopback).
- `eval_gate.py`, `eval_retrieval.py`, `pin_heldout_digest.py`, `regen_grounding_fixture.py`: knowledge evals and fixtures.

## Checks (by hand)

- `check_stt_offline.py`: speech model offline proof.
- `flow_graph_picture.py`: draw a flow's graph.

## Demo

- `demo_store.sh`, `demo_reseed.sh`, `demo_customer.sh`, `demo_voice_enrol.sh`, `demo_caller_wavs.sh`: demo data.
