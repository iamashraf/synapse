# Demo 2: lost card by voice

Status: tooling and spec written. Not yet run. Everything marked "unverified" needs one live dry run.

A caller opens the help page, switches from chat to "Call us", and talks to the agent. The caller verifies on the secure keypad, the agent freezes their debit card after a read-back and orders a replacement. A supervisor watches the live call on the wall. The video carries both voices.

## Use case

- Who: a fictional bank customer ("Ana Demo" in the seed) who lost their debit card.
- Goal: stop the card, get a new one, without ever saying their PIN.
- Why it matters: voice calls use the same gates as chat. The PIN goes from the keypad straight to the bank, never through the agent.

## Flow

1. The caller opens the page on the chat tab, then switches to "Call us" and picks "Lost or stolen card".
2. The caller presses "Call us". The page shows "On a call". The agent says its fixed greeting.
3. The caller says they lost their card. The agent asks for the customer ID by voice. A reseeded caller has no voice print, so it fails and the keypad opens (unverified: whether a voice model is loaded).
4. The caller types customer ID, last 4 digits and PIN on the keypad and presses "Send PIN". The page then shows "We have confirmed it is you" (it polls its own tier every 3 s, because a voice call has no chat stream; the spec asserts it). The caller says "Done".
5. The caller asks to freeze the card, says yes to the read-back, asks for a replacement, says yes, and says thanks. The caller presses "End call" and skips the feedback.
6. The supervisor's page shows the call live, then opens the ended call and reads the transcript.

No one-time code is used on voice. Chat verification sends one; voice does not.

## Run it

Reseed first ([reseed-demo-callers.md](../reseed-demo-callers.md)). The PIN changes on every reseed.

```sh
# 1. caller WAVs (re-run after a reseed only if you changed the persona)
PKI_DIR=<repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh results/demo-out/wav
# 2. the take (headed, from e2e/)
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/02-call.spec.mjs
# 3. mux video and audio (the spec prints this line with the real paths)
scripts/demo_mux.sh results/demo-out/demo-02/caller.webm results/demo-out/demo-02/call-audio.webm results/demo-out/demo-02/demo-02.mp4 \
  --meta results/demo-out/demo-02/call-audio.json --mute-tag id
```

The spec refuses without `DEMO_CONFIRM=1`. It reads the persona from `.secrets/demo/seed-callers.env` (`DEMO_CALLERS` to change, `DEMO_PERSONA` to pick another). It prints no persona value.

Output in `$DEMO_OUT/demo-02/`: `caller.webm`, `supervisor.webm`, `call-audio.webm`, `call-audio.json`, screenshots. Do not commit them. Publish the MP4 as a release asset ([README](../README.md)).

## How the audio works

- The launch flag `CALLER_WAV` is not used. Its WAV plays once for every context and cannot wait for the agent.
- `e2e/demo/audio-mixer.mjs` runs in the page. It replaces `getUserMedia` with a WebAudio source. `say()` plays one WAV as the microphone when the spec says so.
- The same script mixes the caller and every remote track into one stream and records it (Opus, 32 kbps) from page load. A remote level meter tells the spec when the agent has finished a turn (1.5 s quiet).
- When the recorder starts, the page shows black for 600 ms. `demo_mux.sh` finds that frame with `blackdetect`, uses its start as the `-itsoffset`, and cuts the marker off.

## Caller WAVs

`scripts/demo_caller_wavs.sh OUT_DIR` makes nine WAVs with Kokoro (`am_michael`, 16 kHz mono). Each line is one throwaway `podman run --rm` on the `synapse_offline` network. No `podman exec`, no change to a running container.

- The live tts needs a client certificate. Set `PKI_DIR` to a client cert folder with `ca.crt`, `tls.crt` and `tls.key`. The script mounts it read-only. It is a service identity, so use it only on your own machine.
- The customer ID line is read from the seed file. The text goes in over stdin, so it is in no argument list and no log.
- `TTS_URL`, `TTS_NET`, `APP_IMAGE` and `VOICE` override the defaults.

## Muting the spoken customer ID

The owner decided to mute that stretch. The spec tags the ID WAV as `id`, and the recorder stores each tagged span. `--mute-tag id` mutes those spans plus 0.3 s each side (`--pad`). `--mute A-B` mutes a range by hand, in seconds on the audio clock.

The mux checks `volume=0` over a range on a synthetic file: the muted span measured -91 dB, the rest -21 dB, with the offset and trim applied. Listen to every take before upload. The spoken ID can also appear in the console transcript; the spec fails if the ID or PIN does.

## Size and format

H.264 (crf 26, `mpdecimate`) plus Opus 32 kbps mono, `+faststart`. Estimate 2 to 4 MB for 3 minutes. Add `--aac` for an AAC track (Safari). Whether Safari and the GitHub player play Opus in MP4 is unverified.

## Unverified until a live dry run

- WebAudio hears the remote track on the :8901 page, and livekit accepts the replaced microphone.
- Whether the agent asks for the customer ID by voice, and how many misses before the keypad.
- Whether the agent offers to enrol the voice after verifying. The spec has no "No, thanks" line.
- Selectors on the supervisor wall for a live call, and that the transcript is shown for a voice call.
- Which tier the keypad grants, so that freeze works after "Done".
- Turn timing: 4 to 12 s per agent reply, 3 to 4 min in all. About 6 to 10 model requests, about $0.40 booked per voice call (estimates).
- The PIN is typed on the keyboard, so the video shows dots and no key presses.
