# Republish a flow by voice: do it by hand

These steps repeat the demo without the spec, with your own microphone. Addresses are from [demo.md](../demo.md#addresses).

## Before you start

- The studio has the draft `hours_line` with no versions ([Build a flow by voice](../build-a-flow-by-voice/GUIDE.md)).
- The admin login `demo-admin-sup` and its password are in `secrets/demo-roster.md`. You type the password in steps 6, 12 and 15.

## Steps

1. Sign in as `demo-admin-sup` and open http://127.0.0.1:8900/workflows/flow/hours_line. Expect the draft and "No versions yet".
2. Press Test draft. Expect "No problems found."
3. Press Publish. Expect "Published v1." and a v1 row.
4. Open Actions for v1, choose Run gate, confirm. Expect "Gate passed on v1."
5. Open Actions for v1, choose Promote to test, confirm. Expect "v1 is in test."
6. Open Actions for v1, choose Promote to live, confirm. In "Confirm it is you", type the password and press Confirm. Expect "v1 is live in the studio."
7. Open Builder chat, then "Pick a flow to edit with its canvas and chat", then hours_line, then Edit with assistant. Press Start chat, then Start voice input.
8. Say: "Change the hours line flow. If the caller is still not helped after three turns, hand them to a person." Then pause.
9. Expect "Done", then the canvas redraws and the label reads "Draft rev" and a number. The card is under "Saved (1)". Press Stop voice input.
10. In the Main menu press Workflows and open hours_line. Press Test draft, then Publish. Expect "Published v2."
11. On v2: Run gate, then Promote to test. Expect "Gate passed on v2." and "v2 is in test."
12. On v2: Promote to live, type the password. Expect "v2 is live in the studio." and v1 "Retired".
13. On v1: Roll back to this, confirm. Type the password if asked. Expect "Rolled back: v3 is a new candidate."
14. On v3: Run gate, then Promote to test.
15. On v3: Promote to live, type the password. Expect "v3 is live in the studio." and v2 "Retired".

## Reset

None needed: no line points at the flow. To take it out of the studio's live set, open Actions for v3 and choose Retire.
