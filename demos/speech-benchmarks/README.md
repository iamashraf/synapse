# speech-benchmarks: word error rate and first words on this machine

> Status: not recorded. Authored 2026-11-30 and never run: no live take, no fixture dry run. The spec and the narration are written against the current product. Times are filled in after the first accepted take.

Two local speech-to-text models, Parakeet and Whisper, decode the same synthetic test clips offline. A report scores them on errors that matter, word error rate and decode time. A last run streams one clip to a local server and shows when the first words appear. Each screen is one real command and its real output, drawn on a plain page (the pattern of [prompt-promotion-gate](../prompt-promotion-gate/README.md)). Not a live terminal. The spec runs every command off camera first. One seat: the operator's terminal. About 1 minutes, 14 narrated lines (152 words).

## Current product

Written against the current product: `scripts/wer_set.py`, `wer_run.py`, `wer_report.py` and `bench_stt_realtime.py`. The plan says "first-token timing". The voice model's first token (`scripts/measure_first_token.py`) makes counted Claude requests, so it is left out and this demo times the first partial transcript instead. The Kokoro first-audio timing (`bench_tts_stream.py`) needs `kokoro_onnx`, which neither venv has.

## What it shows

| Chapter | On screen | Function ids |
|---|---|---|
| 1 The clips | `.venv/bin/python scripts/wer_set.py`: tiers and a clip total | EV9 |
| 2 Two models | `.venv-stt/bin/python scripts/wer_run.py parakeet` and `... whisper`: `<model>: N clips` | EV9 |
| 3 The report | `.venv/bin/python scripts/wer_report.py`: rows per tier and model, then `PASS` or `FAIL` per condition | EV9 |
| 4 First words | `.venv-stt/bin/python scripts/bench_stt_realtime.py <first clip>`: `first partial at wall ...`, `final at ...` | EV9 |

The spec asserts before the marker: a clip total, a `<model>: N clips` line per model, PASS or FAIL verdict lines in the report, and a `first partial` or `no partial` line. The narration names no number and no verdict.

## What it does not show

- The speech models of the running stack, or the voice model's own first token (spends credit).
- Time to first audio of Kokoro (`bench_tts_stream.py`): `kokoro_onnx` is not importable here.
- A real call.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| `results/wer/` in `DEMO_REPO`: clips, `hyp-parakeet.json`, `hyp-whisper.json` (git-ignored) | Until deleted | `rm -r results/wer` |
| CPU and memory: both models load, and one throwaway mlx_audio server runs on an ephemeral 127.0.0.1 port (180 s limit, offline) | During the take | No voice take may run: the timings would be wrong |

## Prerequisites

- `DEMO_REPO` has `.venv`, `.venv-stt` and `models/` (the main checkout has all three; a worktree needs links). macOS `say` and `afconvert` make the clips.
- No voice take and no other heavy job is running.
- Narration clips: `scripts/demo_narration.sh speech-benchmarks`.

## Owner steps

1. Confirm no voice take is running (the coverage plan: not during EV04).

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/speech-benchmarks
scripts/demo_narration.sh speech-benchmarks
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=$HOME/github_space/synapse npx playwright test -c demo/playwright.config.mjs --headed demo/speech-benchmarks.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D demos/speech-benchmarks/speech-benchmarks-demo.mp4 --seat operator=$D/operator.webm
python3 scripts/check_demo_assets.py
# dry run offline (no command runs), from e2e/: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test ... (fixture console up: cd synapse/console/web && npm run dev:shots)
```
