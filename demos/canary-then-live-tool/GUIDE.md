# Canary, then a live tool: do it by hand

You need the demo connector installed, no live call, and two browser windows for chats plus one for the console. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Sign in to the console as `demo-admin-sup`. Open Tools.
2. Make a tool as a draft on `demo_crm`: `POST /api/tools` with `{"name": "bd11_lookup_1", "title": "Branch lookup demo 1", "connector": "demo_crm"}` (the console has no button for it). Expect it in the list as Draft.
3. Open two chat windows on http://help.localhost:8901/ and say Hello in each. On the console's Live wall, note the two call ids (the older is caller A).
4. Press Approve, then Start canary, each with its confirm. Expect Approved, then Canary.
5. Press Details. Put caller A's call id in Allowed call ids, leave the share at 0 and press Save allow-list.
6. In window A write: Please use the bd11_lookup_1 tool to look up branch code ABC and tell me what it says. In Details, expect an audit row `tools.call` success `tool_ok`.
7. Ask the same in window B. Expect no new `tools.call` row: the tool is not offered to a call that is not listed.
8. Press Activate. Ask again in window B. Expect a second `tool_ok` row.

## Reset

None. The tool stays Active. Use a new tool name to repeat.
