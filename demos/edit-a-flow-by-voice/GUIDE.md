# Edit a flow by voice: do it by hand

These steps repeat the demo without the spec, with your own microphone. Addresses are from [demo.md](../demo.md#addresses).

## Before you start

- [Build a flow by voice](../build-a-flow-by-voice/GUIDE.md) is done: the studio has the draft `hours_line`.
- The admin login `demo-admin-sup` is in `secrets/demo-roster.md`.

## Steps

1. Sign in as `demo-admin-sup` and open Builder chat (`/builder`). Press Start chat, then Start voice input.
2. Say: "Change the hours line flow. If the caller is still not helped after two turns, hand them to a person." Then pause.
3. Expect your words as a "You" message, then "Working", then "Done".
4. Expect a card "Proposed change to hours_line" that lists only the changed parts, each with Was and Now. Expect it to turn to "Saved as draft".
5. Say: "Undo that." Then pause.
6. Expect a second card for hours_line with the reverse change, saved as a draft.
7. Press Stop voice input, then Review draft on the newest card. Expect "Draft hours_line", a higher revision, and no hand-off after two turns in the body.

## Reset

None. The draft stays in the studio and reaches no caller.
