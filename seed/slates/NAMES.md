# Slate name map

Overlay bodies come from a read-only export of the live studio (active version body), renamed by this map. The map applies to ids and to every cross reference (grants, guardrail, tool_results keys, flow agent and `handoff_<agent>` keys, binding flow).
Helper: `scripts/slate_export.mjs` (GET only). Binding numbers are masked in the export, so they are set from each demo's starting state.

| Old id | New id | Used by |
|---|---|---|
| cdone_greeter | orders_greeter | build-a-flow, chat-then-call, explain-a-call, the-orders-call |
| cdone_order | orders_lookup_agent | the-orders-call |
| cdone_policy | orders_policy_agent | the-orders-call |
| cdone_returns | orders_refunds_agent | the-orders-call |
| cdone_wrapup | orders_wrapup_agent | the-orders-call |
| cdone_orders_lookup | order_lookup | the-orders-call |
| cdone_refund_quote | refund_quote | build-a-flow, chat-then-call, explain-a-call, the-orders-call |
| cdone_refund_issue | refund_issue | the-orders-call |
| cdone_guard | orders_guard | every orders folder (the agents name it) |
| cdone_flow | orders_desk_flow | the-orders-call (5 steps); chat-then-call, explain-a-call (derived, 3 steps) |
| cdone_line | orders_desk_line (+15550100195) | the-orders-call, chat-then-call, explain-a-call |
| opening_times_tool | opening_hours_lookup | build-an-agent |
| fnd_rate_m | exchange_rate_lookup | release-gates-and-audit, the-call |
| fnd_hours | branch_hours_lookup | the-call |
| fnd_guard_m | strict_replies | the-call |
| exchange_rate_helper | rates_helper | the-call |
| branch_hours_helper | branch_hours_helper (kept) | the-call |
| flw_rates_hours_ta | rates_and_hours_flow | the-call |
| rates_hours_line_ta | rates_and_hours_line (+15550100193) | the-call |

Not exported, derived: `chat-then-call` and `explain-a-call` `orders_desk_flow` (greeter, person, done) follows the build-a-flow spec assertions. `orders_greeter` there is `cdone_greeter` with grants `[refund_quote]`.
Not in any demo folder: `opening_times_helper/flow/line` (build-an-agent builds them). The MCP sample set (`crm_*`, `delivery_*`, `mcp_demo*`, names kept) lives in `_base/` and is applied on every reset. `rates_helper` in release-gates-and-audit is a draft only (`.draft.json`).
