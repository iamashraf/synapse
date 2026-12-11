# Build by voice

Redo the demo by hand. Sign in to http://127.0.0.1:8900/ as an admin (`demo-admin-2`, password in `secrets/demo-roster.md`). Use a browser that allows the microphone.

The demo needs the live specialist `branch_hours_helper` and the live tool `fnd_hours` (both from the Foundations and Flow demos).

## 1. Open the chat and turn voice on

1. Builder chat, Start chat. Leave the message box empty.
2. Start voice input. The status line reads "Listening". The banner says each valid proposal is saved as a draft, and nothing is published.

## 2. Speak the request

Say: "Make a new flow called voice hours v a. It starts at an agent step called Hours. That step uses the live specialist Branch hours helper with the tool FND Hours. If the caller asks for a person, go to a person in the general queue. When it times out or reaches the turn limit, end the call."

1. The status reads "Hearing you" while you speak, then "Writing down what you said".
2. The text appears as a message from You. The box stays empty and you press nothing.
3. The assistant answers, and the proposal shows on the right with "Low risk" and "Saved as draft". It holds one agent step (exits to a person step and an end step) and "Walk-through: 3 of 3 paths covered".
4. Flow ids take letters and underscores, never digits, and are never free again. The assistant picks the id from what it heard (`voice_hours_va`). Use a new spoken name for each take.

## 3. Release

1. Stop voice input. Review draft shows the whole draft. Submit as a candidate makes version 1.
2. Open in Workflows. Run gate: valid against the current studio set, the flow walk covers every connection, every locked version is still current.
3. Promote to test. Promote to live (asks for your password). History lists Published, Gate run, Promoted to test, Promoted to live.

## Record the take

Run from the repo root. Another demo may use the same stack: use your own `DEMO_OUT`, and another admin if one is in use (the studio holds three open Builder chats per admin; the spec closes its chat at the end).

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out-bv
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh build-by-voice
mkdir -p $DEMO_OUT/build-by-voice/wav
DEMO_SET=voice-request DEMO_SAY="Make a new flow called Voice Hours V C. It starts at an agent step called Hours. That step uses the live specialist Branch hours helper with the tool FND Hours. If the caller asks for a person, go to a person in the general queue. When it times out or reaches the turn limit, end the call." \
  PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/build-by-voice/wav
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 1500; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/build-by-voice.spec.mjs
cd .. && node scripts/demo_split_seats.mjs $DEMO_OUT/build-by-voice voice nonexist voice
```

- `DEMO_ADMIN` picks the admin (default `demo-admin-2`). `DEMO_ONLY=talk` stops after the proposal.
- The spoken name must be new each take: the spec fails if the proposal's flow id exists.
- The mixer's `say` plays the WAV as the microphone and into the recording. That recording is `call-audio.webm`, muxed as the call track of the first seat. A line said while the voice plays (`voice-hearing`) is held until the voice ends: the mux freezes the picture on the cue frame for the delay (check `schedule.json`).
- Seats: `voice` (cards to the assistant wait), `proposal`, `gate`. The waits are cut at the seat markers.
- The spec asserts the saved draft: one agent step on `branch_hours_helper` with `fnd_hours`, one person step, one end step, `handoff_human` to the person step. Chat output varies: if an assertion fails, take again with a new spoken name.
