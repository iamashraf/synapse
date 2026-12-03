# Edit a flow by voice: do it by hand

These steps repeat the demo without the spec, with your own microphone. Addresses are from [demo.md](../demo.md#addresses).

## Before you start

- [Build a flow by voice](../build-a-flow-by-voice/GUIDE.md) is done: the studio has the draft `hours_line`.
- The admin login `demo-admin-sup` is in `secrets/demo-roster.md`.

## Steps

1. Sign in as `demo-admin-sup` and open `/builder/flows/hours_line`. Expect the canvas and a label "Draft rev" and a number. Press Start chat, then Start voice input.
2. Say: "Change the hours line flow. If the caller is still not helped after two turns, hand them to a person." Then pause.
3. Expect your words as a "You" message, then "Working", then "Done".
4. Expect the canvas to redraw and the revision in the label to go up. Open "Saved (1)": a card "Proposed change to hours_line" lists only the changed parts, each with Was and Now.
5. Say: "Undo that." Then pause.
6. Expect the revision to go up again, and "Saved (2)" to hold a second card with the reverse change.
7. Press Stop voice input. Expect the label with a higher revision, and a canvas without the hand-off after two turns.

## Reset

None. The draft stays in the studio and reaches no caller.
