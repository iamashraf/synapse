# Build and publish a flow, by hand

Redo the demo yourself on the local demo stack. Each step says what to do and what you should see.

## Before you start

- Stack up, see [demo.md](../demo.md) "Before you start". Console: http://127.0.0.1:8900/.
- Sign in as `demo-admin-sup` (admin and supervisor). The password is in `secrets/demo-roster.md`.
- Pick a time when nobody else uses the Branch hours and fees number.

## Seed the flow once

The console has no New flow button. Create `publish_demo_line` from the signed-in browser's developer console (skip this if it exists; it stays for good):

```js
const { csrf } = await (await fetch('/api/me')).json();
const agent = { id: 'help', type: 'agent', agent: 'general_help', tools: ['search_knowledge'], max_turns: 200, timeout_s: 1800 };
const graph = { schema: 1, flow: 'publish_demo_line', start: 'help', description: 'Throwaway flow for the demo Build and publish a flow.',
  nodes: [agent, { id: 'bye', type: 'end' }], edges: [{ from: 'help', event: 'timeout', to: 'bye' }, { from: 'help', event: 'max_turns', to: 'bye' }] };
(await fetch('/api/flows/publish_demo_line/drafts', { method: 'POST', headers: { 'content-type': 'application/json', 'x-csrf-token': csrf }, body: JSON.stringify({ graph, base: null }) })).status;
```

Expect `201`. If the flow already has a published version with `escalate_1`, the publish dialog in step 8 will not say "1 step added": first roll back to a version without it and publish that.

## Edit the flow

1. Open **Flows**, press **Show versions of publish_demo_line**, then **Open** on the top row. Expect the canvas and "No problems" in the top bar.
2. Press **Add step**, pick **Hand to a person**. Expect a new step `escalate_1`. Press **Tidy** to lay the steps out.
3. In the step's **Queue** field type `general`, then press Tab. Expect an **Issues** list with "Error: not reachable from start" and "1 problem" in the top bar.
4. Hover **Save draft**. Expect it off, with "Fix 1 error before saving."
5. Click the `help` step, open **Connections**. On the row "timeout to bye", set **Goes to** to `escalate_1`. Expect "No problems".
6. Press **Save draft**. Expect "Draft saved. Saved as vN. It is a draft until it is published." and the Draft pill.

## Publish with SHA-256

7. Hover the short hash next to the state pill. Expect a tooltip "SHA-256" and the full hash. The bar shows the short hash only on a window 1360 px wide or more.
8. Press **Publish vN** in the bar. Expect "1 step added (escalate_1)." and "No caller gets vN yet." Press **Publish vN** in the dialog.
9. Expect "Published vN" and three gate checks, each "Passed": Flow is valid, Prompts are active, Every route can be walked. Press **Close**. The bar reads Published; the hash is the same as in step 7.

## Test it in a chat

10. Open **Lines**. On Branch hours and fees press **Change version...**, pick `publish_demo_line` and the new version, press **Switch to publish_demo_line vN**. Expect "Branch hours and fees updated. It now runs publish_demo_line vN." Note the flow and version it had before.
11. Open **Caller simulator**. Pick **Chat with us**, then the Branch hours and fees line, which now reads "Answered by publish_demo_line vN". Press **Start chat**.
12. Expect "Place a real test call?". Press **Place the test call**.
13. Type "What are your branch opening hours?" and press Send. Expect an answer within a minute. Note the chat's **Ref** at the top (a 32 character id), then press **End chat**.
14. Open the chat's call page: http://127.0.0.1:8900/wall/ followed by the Ref from step 13 (the Live wall lists live calls only, so an ended chat has no row there). Expect "Chat ended", the Flow fact `publish_demo_line@vNNN` and the **Path taken** list with `help`.

## Reset

15. Open **Lines** and put Branch hours and fees back on the flow and version from step 10. Expect its row to name that flow again.
16. The flow and its versions stay: there is no delete. To start over, publish a version with the old steps, or roll back on the flow's **Versions** tab.
