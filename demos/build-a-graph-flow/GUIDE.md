# Build it by voice: do it by hand

You finish a call flow in the editor, publish it and point a phone number at it. The voice build is not possible yet, so you do it by clicking.

## Before you start

- Login: `demo-admin-sup` from `secrets/demo-roster.md`. Console: http://127.0.0.1:8900/.
- The console must run with `FLOW_EXEC=graph`, or step 9 is refused.
- `demo_graph_flow` must have a draft without the key `frozen`. The spec saves one. By hand, delete the freeze step's set and the key in the State panel, then Save draft.
- Note what "Lost or stolen card" runs now (Lines page). You put it back at the end.

## Steps

1. Open Flows. Press "Show versions of demo_graph_flow" and open the newest version.
2. Select `lost_card`. On Parameters, expect two tools ticked.
3. Select `freeze_review`. It is the step where a person approves.
4. Select `to_general`. Expect "Flow to call" to say `general_line`.
5. Press State. In "Flow state", press Add key. Name `frozen`, type "Yes or no", "When a step sets it again": "Stays on". Press Add key.
6. Select `freeze`. On Connections, in "ok to to_general", pick `frozen` under "Set a key". Expect Yes.
7. Press Save draft. Expect "Draft saved." and "No problems".
8. Press "No problems", then open "Graph picture (Mermaid)".
9. Press Publish, read the dialog and confirm. Expect every gate check Passed.
10. Open Documents (`/knowledge/documents`). Expect an approved braille statements document.
11. Open Lines. Change "Lost or stolen card" to `demo_graph_flow` and the version you published. Press "Switch to".

## Reset

After [ai-agent-handles-a-call](../ai-agent-handles-a-call/GUIDE.md), set "Lost or stolen card" back to the flow and version you noted. The flow versions stay.
