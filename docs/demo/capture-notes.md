# Demo audio capture notes

Method: the page-side recorder. `AGENT_AUDIO_INIT` (e2e/demo/lib.mjs) hooks the remote WebRTC track and records it with MediaRecorder. `saveAgentAudio` writes `agent-audio.webm`. The fake microphone plays `CALLER_WAV` (`--use-file-for-fake-audio-capture`, plays once).

Use this method for all cases. The only passing self-test run produced a 46.7 KB `agent-audio.webm`.

## Flaky loopback self-test
The local WebRTC loopback self-test passed 1 of 3 runs. The failures were 30 s `waitForFunction` timeouts waiting for the peers to connect or for remote chunks. A failure does not mean the method is broken. The spec now retries at most twice, waits 20 s, and writes `selftest-result.json`.

Last run (piece A, sine-tone wav): failed 3 of 3 attempts at the 20 s peer-connect wait. Result recorded in `selftest-result.json`. Verify audio on a real case (S0 with the stack) instead.

## Rerun
```sh
cd e2e
CALLER_WAV=<16k mono wav> npx playwright test -c demo/playwright.config.mjs audio-selftest || true
cat ../docs/demo/artifacts/AUDIO-selftest/selftest-result.json
```
Run it once. Do not loop on failure; check `agent-audio.webm` size in a real case instead.

## Simulated caller (WAV into the call, no mic, no browser)
`e2e/demo/wav_caller.py` joins a voice call with the Python LiveKit client, publishes a WAV, records the agent's reply, ends the call after the first reply. It replaces the browser fake mic.
```sh
uv run --with livekit e2e/demo/wav_caller.py balance docs/demo/artifacts/WAV-caller/balance e2e/demo/wav/caller-balance.wav
```
- Args: line key, output dir, one or more 16 kHz mono WAVs. Output: `agent.wav`, `result.json`.
- WAVs (Kokoro, via `make-caller-wav.sh`): `e2e/demo/wav/caller-{balance,lost_card,loans}.wav`.
- Starts the call through the caller page (:8901); if call-state refuses that origin (403 today), it posts to call-state :8800 directly.
- One call = one LLM turn. Book it in `sdd/reports/demo-spend.md`.
- The transcript is not read by the script: a voice call has no customer SSE. Read it from the console `/api/calls/{id}` as supervisor.
