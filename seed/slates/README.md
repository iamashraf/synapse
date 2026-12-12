# Slate overlays

One folder per demo: `seed/slates/<demo>/<kind>/<name>.json`. Kinds: tool, guardrail, policy, template, agent, flow, binding.
The body is the object's draft body, as the studio parses it. A folder holds exactly the starting state that demo lists under
"Starting state" in `demos/<demo>/README.md`, and nothing else.

Apply to the running studio (off camera): `scripts/studio_reset.sh <demo> --yes` resets it in place, then seeds the base agents and this overlay.
Order is fixed (tool, guardrail, policy, template, agent, flow, binding). A second run changes nothing. Agent bodies run paid model evals.
A binding may omit `version`: it takes the active version of the flow released just before it.
`_example` is a format sample, never applied by a demo.
