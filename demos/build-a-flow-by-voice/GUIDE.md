# Build a flow by voice: do it by hand

These steps repeat the demo without the spec, with your own microphone. Addresses are from [demo.md](../demo.md#addresses).

## Before you start

- The stack runs the `studio-assistant` profile, `stt-relay` and host Whisper (see the README's Prerequisites).
- The admin login `demo-admin-sup` is in `secrets/demo-roster.md`.
- Pick a flow name the studio does not have yet. The steps say `hours_line`.

## Steps

1. Open http://127.0.0.1:8900/ and sign in as `demo-admin-sup`. Open Builder chat (`/builder`).
2. Press Start chat. Expect an empty conversation and a message box.
3. Press Start voice input. Allow the microphone if the browser asks. Expect "Listening. Pause to send what you said."
4. Say: "Make a new flow called hours line. It greets the caller, answers branch opening hours from the approved documents, and hands the caller to a person if they ask for one." Then pause.
5. Expect "Writing down what you said", then your words as a "You" message, then the job status "Working".
6. Wait for the job status "Done". Expect a card "Proposed change to hours_line" in Proposed changes. If the status is "Refused", the chat hit a cap: see the README.
7. Expect the card to turn to "Saved as draft" by itself (voice mode saves each valid proposal).
8. Press Stop voice input. On the card, press Review draft. Expect "Draft hours_line" and the whole draft.
9. Press Open in Workflows. Expect the flow page with its draft and "No versions yet".
10. Press Test draft. Expect "No problems found."

## Reset

None. The draft stays in the studio and reaches no caller. A second run needs a new flow name.
