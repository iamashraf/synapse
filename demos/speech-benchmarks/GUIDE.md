# Speech benchmarks: do it by hand

These steps score both speech models from a terminal in the main checkout. Everything is free and offline, and heavy: do not run it during a voice take.

## Before you start

- `.venv`, `.venv-stt` and `models/` exist.
- No voice take is running.

## Steps

1. Run `.venv/bin/python scripts/wer_set.py`. Expect clip counts per tier and `total N clips`.
2. Run `.venv-stt/bin/python scripts/wer_run.py parakeet`, then `... whisper`. Each prints `<model>: N clips`.
3. Run `.venv/bin/python scripts/wer_report.py`. Expect a table per tier and model, then `PASS` or `FAIL` for each condition, and the flips per model.
4. Pick a clip from `results/wer/manifest.json` and run `.venv-stt/bin/python scripts/bench_stt_realtime.py results/wer/<clip>`. Expect `first partial at wall ...s` and `final at ...`.

## Reset

`rm -r results/wer` removes the clips and results.
