# Build a graph flow: do it by hand

You finish a call flow in the editor, publish it, point a phone number at it and test it in a chat. The voice build is not possible yet, so you do it by clicking.

## Before you start

- Login: `demo-admin-sup` from `secrets/demo-roster.md`. Console: http://127.0.0.1:8900/.
- The console must run with `FLOW_EXEC=graph`, or step 12 is refused.
- `demo_graph_flow` must have a draft without the key `frozen`. The spec saves one. By hand, delete the freeze step's set and the key in the State panel, then Save draft.
- Note what "Lost or stolen card" runs now (Lines page). You put it back at the end.

## Steps

1. Open Flows. Press "Show versions of demo_graph_flow" and open the newest version.
2. Select `lost_card`. On Parameters, expect three tools ticked.
3. Select `order_review`, where a person approves a replacement order, then `order_confirm`, where the caller confirms. The freeze has no review.
4. Select `to_general`. Expect "Flow to call" to say `general_line`.
5. Open Documents (`/knowledge/documents`). Expect an approved braille statements document. Go back to the flow.
6. Press State. In "Flow state", press Add key. Name `frozen`, type "Yes or no", "When a step sets it again": "Stays on". Press Add key.
7. Select `freeze`. On Connections, in "ok to to_general", pick `frozen` under "Set a key". Expect Yes.
8. Select `freeze_confirm`. In "no to lost_card", expect a route: `declines` is 2, go to `human`.
9. Press Save draft. Expect "Draft saved." and "No problems".
10. Press "No problems", then open "Graph picture (Mermaid)".
11. Open Prompts (`/prompts`). For `front_door`, `lost_card` and `general_help`: open it, click the "Registry active" row, read "File hash", "Changed", "Gate" and "Release history".
12. Back in the flow, press Publish, read the dialog and confirm. Expect every gate check Passed.
13. Open Lines. Change "Lost or stolen card" to `demo_graph_flow` and the version you published. Press "Switch to".
14. Open Caller simulator. Pick "Chat with us" and "Lost or stolen card". Press Start chat, then "Place the test call".
15. Ask "What can you help me with on this line?". After the reply, press End chat.
16. Open `/wall/<call id>`. Expect the flow and version, and `front` under "Path taken".
17. Under "Turns to explain", press "Why the AI replied as it did at ...". Read "Prompt in use" and "Flow steps". Close it and read the cost.

## Reset

After [ai-agent-handles-a-call](../ai-agent-handles-a-call/GUIDE.md), set "Lost or stolen card" back to the flow and version you noted. The flow versions stay.
