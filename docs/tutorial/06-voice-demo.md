# 6. Voice demo

A caller can talk to the agent in the browser. If you have no microphone, a scripted caller plays a WAV file into a real call.

## In the browser

1. Open http://help.localhost:8901/ and click "Call us".
2. Allow the microphone.
3. The page joins LiveKit at `wss://call.localhost:9980` and the agent greets you.

Browser voice is unverified (row 15).

## Without a microphone

The scripted caller joins a call, plays the WAV and records the agent's reply. It needs `uv` and books one entry in the spend ledger. It makes a real model call, so it refuses to run without the opt-in flags.

```sh
DEMO_LLM_OK=1 uv run --with livekit e2e/demo/wav_caller.py main OUTDIR \
  e2e/demo/wav/caller-balance.wav --live
```

- `main` is the line key. Other keys: `lost_card`, `balance`, `loans`, `general`.
- Sample WAVs live in `e2e/demo/wav/`.
- `OUTDIR` receives `agent.wav` (the reply) and `result.json`.
- The script refuses to run above the approved $20 cap. A call costs about $0.001 in practice and is booked at $0.01.
- The ledger path is set in `e2e/demo/spend_gate.py`. Change it for your checkout.

Read the transcript in the console, on the call detail page, as a supervisor.

A good run has `greeted`, `agent_heard` and `end_status: 200` in `result.json`.

Verified: row 14.
