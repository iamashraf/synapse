# Slate overlays

An overlay is a folder of the same shape as `seed/sample-bank/mcp-apps/`: `seed/slates/<name>/<kind>/<name>.json`. Kinds: tool, guardrail, policy, template, agent, flow, binding.
The body is the object's draft body, as the studio parses it.

Apply to the running studio: `scripts/studio_reset.sh <name> --yes` resets it in place, then seeds the base agents and the overlay.
Order is fixed (tool, guardrail, policy, template, agent, flow, binding). A second run changes nothing. Agent bodies run paid model evals.
A binding may omit `version`: it takes the active version of the flow released just before it.
`_example` is a format sample, never applied.

`seed/sample-bank/mcp-apps/` is not an overlay: `studio_reset.sh` applies it after the base seed and before the overlay on every run, `base` included. It holds the MCP sample set (tools `crm_*`, `delivery_*`, agent `mcp_demo_agent`, flow `mcp_demo_flow`, binding `mcp_demo` with no number), exported read-only from the live active versions.
A file `<kind>/<name>.draft.json` is a draft only: it is created (as `seed`) after everything else is live and never submitted. A name that already has a draft or any version is left alone.
