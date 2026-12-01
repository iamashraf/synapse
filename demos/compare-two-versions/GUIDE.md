# Compare two versions: do it by hand

Two steps are only possible with a seeded flow: the repeat needs the throwaway flow `bd02_compare` with three versions, which the spec makes by API. By hand, use any flow with three versions. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Open http://127.0.0.1:8900/ and sign in with the admin login from `secrets/demo-roster.md`. Open Flows.
2. Press Show versions of a flow with three or more versions. Press Open on the newest one.
3. Press the Changes tab above the canvas. Expect the heading "Changes from vN to vM" and a summary line.
4. Open the Compare with list and choose the first version. Expect a longer summary, for example "1 step added, 1 changed, 1 connection added, 1 connection removed".
5. Press a change card. Expect the canvas to show that step.
6. Press the Editor tab to leave. Expect no version was saved.

## Reset

Nothing to reset. Comparing writes nothing.
