# Slate overlays

One folder per demo: `seed/slates/<demo>/<kind>/<name>.json`. Kinds: tool, guardrail, policy, template, agent, flow, binding.
The body is the object's draft body, as the studio parses it. A folder holds exactly the starting state that demo lists under
"Starting state" in that demo's README (demo sources are outside the repo), and nothing else.

Apply to the running studio (off camera): `scripts/studio_reset.sh <demo> --yes` resets it in place, then seeds the base agents and this overlay.
Order is fixed (tool, guardrail, policy, template, agent, flow, binding). A second run changes nothing. Agent bodies run paid model evals.
A binding may omit `version`: it takes the active version of the flow released just before it.
`_example` is a format sample, never applied by a demo.

`_base/` is not a demo: `studio_reset.sh` applies it after the base seed and before the overlay on every run, `base` included. It holds the MCP sample set (tools `crm_*`, `delivery_*`, agent `mcp_demo_agent`, flow `mcp_demo_flow`, binding `mcp_demo` with no number), exported read-only from the live active versions.
A file `<kind>/<name>.draft.json` is a draft only: it is created (as `seed`) after everything else is live and never submitted. A name that already has a draft or any version is left alone. `release-gates-and-audit/agent/rates_helper.draft.json` is one.
