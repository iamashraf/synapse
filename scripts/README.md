# scripts

An index of what is here, by group. Each file's header says how to run it. `COMPOSE_PROJECT` (default `synapse`) sets the container and volume names every stack script uses.

## Stack and setup

- `setup.sh`: one-time setup of a fresh clone: environments, models, forks, images.
- `synapse`: secrets and certificate CLI (`doctor`, `init`, `rotate`; see `docs/setup.md`).
- `stack.sh`: start, stop, reset and inspect the stack.
- `build_images.sh`, `app_src_id.sh`: build the images; the id of what the app image copies.
- `fetch_models.py`, `fetch_forks.sh`, `verify_manifest.py`: fetch and verify what `deploy/manifest.toml` pins.
- `pki.py`, `wt_cert.py`, `restart_langfuse.sh`: the certificate engine, the QUIC certificate and the renewal hook.
- `ollama_models.sh`, `ollama_smoke.sh`: local model management and a smoke test.
- `prove_mtls_compose.py`, `scan_images.sh`: a live mTLS proof and an image scan, run on demand.

## Operations

- `backup.sh`, `backup_store.py`: nightly backup and restore into staging (`docs/runbooks/backup-restore.md`).
- `callstate_pg.sh`, `remask_pg.sh`, `remask_stored.py`, `pg_lock_report.py`: call-state Postgres and stored-text tools.
- `audit_verify.py`, `merge_audit.py`: check an audit chain; list lines a merge dropped.
- `call_story.sh`, `check_trace_completeness.py`, `check_inspect_clean.sh`: look at one call; check traces and secrets on the live stack.
- `check_compose_secrets.py`: no credential inline in compose.
- `studio_reset.sh`, `replay.py`: reset the studio; replay a recorded call against a candidate.

## Tests and checks

- `run_tests.py`, `test_fast.sh`, `test_slot.sh`, `race_check.sh`: the test runner, the smoke tier, the slot limit, a race hunt.
- `preflight*.py`: the demo preflight (console, gateway and call-state on loopback).
- `eval_gate.py`, `eval_retrieval.py`, `eval_general_help.py`, `pin_heldout_digest.py`, `regen_grounding_fixture.py`: knowledge evals and fixtures.

## Benchmarks and probes (by hand)

- `wer_*.py`, `wer_refs.json`: the speech word-error harness (`docs/local-models.md`).
- `bench_stt_realtime.py`, `bench_tts_stream.py`, `eot_probe.py`, `check_stt_offline.py`, `record_tts_down.py`: speech model checks.
- `cache_count_tokens.py`, `cache_replay.py`: prompt cache sizing and hit ratio.
- `parity_live.sh`, `room_text_probe.py`, `monitor_spike.py`: live engine, room and monitor probes.
- `flow_graph_picture.py`: draw a flow's graph.

## Demo

- `demo_store.sh`, `demo_reseed.sh`, `demo_wipe.sh`, `demo_customer.sh`, `demo_voice_enrol.sh`, `demo_caller_wavs.sh`: demo data.
- `seed_red_team_demo.py`, `slate_export.mjs`, `check_demo_assets.py`: demo red team, overlays and asset check.
